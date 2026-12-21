"""Every recording opens on its finished screen, so no still of it is a blank terminal.

The president's look at Your first target (rc4 lot): the two recordings there showed as an empty
terminal, the Espilon header and a bare `$`, because a page, a screenshot, reduced motion and every
preview that does not animate show a GIF's first frame, and that frame was the recording's opening.
scripts/gif_still.py puts the composed last screen first (scripts/record_demos.py runs it on every
recording); the recording's own opening frame then lasts a moment only, and the last frame, the
whole session, is untouched.
"""

import pathlib
import struct
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMOS = ROOT / "docs" / "assets" / "demos"
sys.path.insert(0, str(ROOT / "scripts"))
import gif_still  # noqa: E402

GIFS = sorted(DEMOS.glob("*.gif"))


@pytest.mark.parametrize("path", GIFS, ids=[p.name for p in GIFS])
def test_the_first_frame_is_the_finished_screen(path):
    data = path.read_bytes()
    gif = gif_still.parse(data)
    shots = gif_still.screens(gif)
    assert shots[0] == gif_still.reduce_colours(shots[-1]), "the first frame is not the last screen"
    assert None not in shots[0], "the first frame leaves pixels undrawn"
    first = gif["frames"][0]
    assert (first["x"], first["y"], first["w"], first["h"]) == (0, 0, gif["width"], gif["height"])
    hold = struct.unpack("<H", first["gce"][1:3])[0]
    assert hold == gif_still.HOLD
    # the recording's own opening frame is short: the typing follows at once
    assert struct.unpack("<H", gif["frames"][1]["gce"][1:3])[0] == gif_still.START


def test_the_colour_reduction_changes_almost_nothing():
    """Only the anti-aliased edge pixels past 256 colours move, to a colour next to theirs."""
    data = (DEMOS / "toy-gatt.gif").read_bytes()
    final = gif_still.screens(gif_still.parse(data))[-1]
    reduced = gif_still.reduce_colours(final)
    moved = [(a, b) for a, b in zip(final, reduced) if a != b]
    assert len(moved) < len(final) / 1000
    assert all(max(abs(x - y) for x, y in zip(a, b)) <= 16 for a, b in moved)


def test_the_codec_round_trips_and_is_idempotent():
    pixels = [(k * 7) % 5 for k in range(5000)] + [3] * 9000
    assert gif_still.lzw_decode(3, gif_still.lzw_encode(3, pixels), len(pixels)) == pixels
    data = (DEMOS / "probe-demo.gif").read_bytes()
    assert gif_still.still_first(data) == data

