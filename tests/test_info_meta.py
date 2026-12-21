"""`probe info` prints the target's `capabilities.meta`, as the wire specification says it does.

The ninth docs review (MINEUR 1): the Deploy probe-bridge page sends the operator of a service to
`rx_buf_max` and `rx_dropped` "in `probe info`", and the specification says a server may put any
key in `meta` and `probe info` prints them; `probe info` printed none of them (only `line_baud`, as
its line rate). It now prints a second line, `meta: key=value   key=value ...`, in the server's
order, when there is anything to print: each key and value rendered by the one safe renderer
(control characters escaped, nested values flattened, lengths bounded) and at most 32 keys, since
everything in it comes from the target. `line_baud` stays where it was, on the first line.
"""

import pytest

from espilon_probe import cli

from _mock_bridge import serve_mock

CAPS = {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"], "shape": "stream"}


def _info(capsys, meta):
    srv, port = serve_mock({**CAPS, "meta": meta}, lambda msg: None)
    try:
        assert cli.main(["--target", f"tcp://127.0.0.1:{port}", "info"]) in (0, None)
    finally:
        srv.shutdown()
        srv.server_close()
    return capsys.readouterr().out.splitlines()


def test_a_serial_bridge_shows_its_buffer_and_its_drops(capsys):
    out = _info(capsys, {"port": "/dev/ttyACM0", "baud": 115200, "rx_dropped": 2097152,
                         "rx_buf_max": 1048576})
    assert len(out) == 2, out
    assert out[0].startswith("backend: virtual   protocol: uart"), out
    assert out[1] == ("meta: port=/dev/ttyACM0   baud=115200   rx_dropped=2097152   "
                      "rx_buf_max=1048576"), out


def test_no_meta_no_line(capsys):
    assert len(_info(capsys, {})) == 1


def test_the_line_rate_is_said_once(capsys):
    out = _info(capsys, {"port": "/dev/ttyUSB0", "baud": 74880, "line_baud": 74853})
    assert out[0].endswith("   line rate: 74853 baud"), out
    assert out[1] == "meta: port=/dev/ttyUSB0   baud=74880", out


def test_what_a_hostile_target_puts_there_is_inert_and_bounded(capsys):
    meta = {"\x1b]0;pwned\x07": "x", "fake": "1\nbackend: forged", "nested": {"a": [1, True, None]},
            "long": "A" * 100_000}
    meta.update({f"k{i}": i for i in range(40)})
    out = _info(capsys, meta)
    assert len(out) == 2, out                                   # no forged line
    line = out[1]
    assert "\x1b" not in line and "\x07" not in line and "\\x1b]0;pwned\\x07=x" in line, line
    assert "fake=1\\x0abackend: forged" in line, line
    assert "nested=a=1, true, " in line, line
    assert "A" * 100 not in line and len(line) < 32 * 130, len(line)
    assert line.endswith("(+12 more)"), line[-80:]


def test_at_most_32_keys_are_printed(capsys):
    # The rc7 review's metanocap mutant (every key printed) passed the test above: 44 keys and its
    # length bound both fit. The cap itself, counted.
    line = _info(capsys, {f"k{i}": i for i in range(10_000)})[1]
    assert line == ("meta: " + "   ".join(f"k{i}={i}" for i in range(32))
                    + "   (+9968 more)"), line[:200] + " ... " + line[-80:]


@pytest.mark.parametrize("meta, want", [({"n": 1.5}, "n=1.5"), ({"b": False}, "b=false"),
                                        ({"s": ""}, "s="), ({"z": None}, "z=")])
def test_scalars_render_as_the_renderer_says(capsys, meta, want):
    assert _info(capsys, meta)[1] == f"meta: {want}"
