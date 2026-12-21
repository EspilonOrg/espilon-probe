"""Put the finished screen of a terminal recording first, so its first frame is never blank.

    python scripts/gif_still.py docs/assets/demos/*.gif

A page shows a GIF's first frame before it plays, with reduced motion, in a screenshot and in
every preview that does not animate (a GitHub or PyPI still, a chat unfurl). A recording that
opens on its header and an empty prompt is then a dark box with a `$` in it. This script decodes
the recording, composes its last frame (the whole session on screen), and inserts that composed
screen as a full frame before the first one, shown HOLD centiseconds; the recording's own opening
frame (header and prompt) is shortened to START centiseconds, so the typing follows at once. The
last frame is untouched, so a recording still ends on the finished screen.

Idempotent: a recording whose first frame already is its last screen is left as it is. Pure
standard library (a GIF LZW decoder and encoder below); it refuses, rather than guesses, a GIF it
cannot read exactly (an unknown block, a disposal method it does not implement). A final screen
with more than 256 colours (each frame has its own table) keeps its 256 most frequent and maps the
few others, anti-aliased edge pixels, to the nearest one. scripts/record_demos.py runs it on every
recording it renders.
"""

from __future__ import annotations

import struct
import sys

HOLD = 300                  # centiseconds the finished screen is shown first
START = 30                  # centiseconds the recording's own first frame (header, prompt) stays


def _sub_blocks(data: bytes, i: int) -> tuple[bytes, int]:
    """The concatenated sub-blocks starting at `i`, and the index after their terminator."""
    out = bytearray()
    while True:
        n = data[i]
        i += 1
        if n == 0:
            return bytes(out), i
        out += data[i:i + n]
        i += n


def _table(data: bytes, i: int, flags: int) -> tuple[list[tuple[int, int, int]] | None, int]:
    if not flags & 0x80:
        return None, i
    n = 2 << (flags & 7)
    raw = data[i:i + 3 * n]
    return [tuple(raw[k:k + 3]) for k in range(0, 3 * n, 3)], i + 3 * n


def lzw_decode(min_size: int, data: bytes, count: int) -> list[int]:
    """The `count` colour indices of one image's LZW stream."""
    clear, end = 1 << min_size, (1 << min_size) + 1
    size = min_size + 1
    table = [[k] for k in range(clear)] + [[], []]
    out: list[int] = []
    prev = None
    bits = nbits = 0
    pos = 0
    while len(out) < count:
        while nbits < size:
            if pos >= len(data):
                raise ValueError("LZW stream ended early")
            bits |= data[pos] << nbits
            pos += 1
            nbits += 8
        code = bits & ((1 << size) - 1)
        bits >>= size
        nbits -= size
        if code == clear:
            table = [[k] for k in range(clear)] + [[], []]
            size, prev = min_size + 1, None
            continue
        if code == end:
            break
        if prev is None:
            entry = table[code]
        elif code < len(table):
            entry = table[code]
            if len(table) < 4096:               # a full table takes no entry (deferred clear)
                table.append(prev + entry[:1])
        elif code == len(table) and len(table) < 4096:
            entry = prev + prev[:1]
            table.append(entry)
        else:
            raise ValueError(f"bad LZW code {code}")
        out.extend(entry)
        prev = entry
        if len(table) == (1 << size) and size < 12:
            size += 1
    if len(out) < count:
        raise ValueError("LZW stream shorter than its image")
    return out[:count]


def lzw_encode(min_size: int, pixels: list[int]) -> bytes:
    """The LZW stream of `pixels`, with a clear code whenever the table is full."""
    clear, end = 1 << min_size, (1 << min_size) + 1
    out = bytearray()
    bits = nbits = 0

    def emit(code: int, size: int) -> None:
        nonlocal bits, nbits
        bits |= code << nbits
        nbits += size
        while nbits >= 8:
            out.append(bits & 0xFF)
            bits >>= 8
            nbits -= 8

    size = min_size + 1
    table: dict[tuple[int, ...], int] = {}
    nxt = end + 1
    emit(clear, size)
    w: tuple[int, ...] = ()
    for p in pixels:
        wk = w + (p,)
        if not w or wk in table:
            w = wk
            continue
        emit(table[w] if len(w) > 1 else w[0], size)
        if nxt < 4096:
            table[wk] = nxt
            nxt += 1
            if nxt > (1 << size) and size < 12:
                size += 1
        else:
            emit(clear, size)
            table, nxt, size = {}, end + 1, min_size + 1
        w = (p,)
    if w:
        emit(table[w] if len(w) > 1 else w[0], size)
    emit(end, size)
    if nbits:
        out.append(bits & 0xFF)
    return bytes(out)


def parse(data: bytes) -> dict:
    """The GIF's screen, global table, the offset of its first frame, and its frames, each with
    its control block, position, size, local table, indices and the byte span it occupies."""
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("not a GIF")
    width, height, flags, bg, _ = struct.unpack("<HHBBB", data[6:13])
    gct, i = _table(data, 13, flags)
    frames, gce, first, start = [], None, None, None
    while True:
        b = data[i]
        if b == 0x3B:
            break
        if b == 0x21:
            label = data[i + 1]
            if label == 0xF9:
                if first is None:
                    first = i
                start = i
                body, j = _sub_blocks(data, i + 2)
                gce = body
            else:
                _, j = _sub_blocks(data, i + 2)
            i = j
        elif b == 0x2C:
            if first is None:
                first = i
            if start is None:
                start = i
            x, y, w, h, f = struct.unpack("<HHHHB", data[i + 1:i + 10])
            if f & 0x40:
                raise ValueError("an interlaced frame: not implemented")
            lct, j = _table(data, i + 10, f)
            min_size = data[j]
            stream, j = _sub_blocks(data, j + 1)
            frames.append({"gce": gce, "x": x, "y": y, "w": w, "h": h, "table": lct,
                           "min": min_size, "stream": stream, "span": (start, j)})
            gce, start, i = None, None, j
        else:
            raise ValueError(f"unknown GIF block 0x{b:02x} at {i}")
    return {"width": width, "height": height, "gct": gct, "bg": bg, "first": first,
            "frames": frames}


def _control(gce: bytes | None) -> tuple[int, int | None, int]:
    """(disposal, transparent index or None, delay) of a frame's control block."""
    if not gce:
        return 0, None, 0
    packed, delay, tr = gce[0], struct.unpack("<H", gce[1:3])[0], gce[3]
    return (packed >> 2) & 7, (tr if packed & 1 else None), delay


def screens(gif: dict) -> list[list[tuple[int, int, int] | None]]:
    """The composed screen (RGB per pixel, None where nothing was drawn) after each frame."""
    W, H = gif["width"], gif["height"]
    canvas: list[tuple[int, int, int] | None] = [None] * (W * H)
    out = []
    for fr in gif["frames"]:
        disposal, transparent, _ = _control(fr["gce"])
        if disposal not in (0, 1, 2, 3):
            raise ValueError(f"disposal method {disposal}: not implemented")
        table = fr["table"] or gif["gct"]
        if table is None:
            raise ValueError("a frame with no colour table")
        before = list(canvas) if disposal == 3 else None
        idx = lzw_decode(fr["min"], fr["stream"], fr["w"] * fr["h"])
        for row in range(fr["h"]):
            y = fr["y"] + row
            if y >= H:
                break
            base = y * W
            for col in range(fr["w"]):
                x = fr["x"] + col
                if x >= W:
                    break
                c = idx[row * fr["w"] + col]
                if c != transparent:
                    canvas[base + x] = table[c]
        out.append(list(canvas))
        if disposal == 2:
            for row in range(fr["h"]):
                y = fr["y"] + row
                for col in range(fr["w"]):
                    if y < H and fr["x"] + col < W:
                        canvas[y * W + fr["x"] + col] = None
        elif disposal == 3:
            canvas = before
    return out


def reduce_colours(screen: list, limit: int = 256) -> list:
    """`screen` with at most `limit` colours: the frames of a recording each carry their own table,
    so the composed last screen can hold more than one frame may. The `limit` most frequent
    colours stay; each other one (an anti-aliased edge pixel, a few hundred at most) becomes the
    nearest of them. A screen within the limit is returned as it is."""
    counts: dict = {}
    for p in screen:
        counts[p] = counts.get(p, 0) + 1
    if len(counts) <= limit:
        return screen
    kept = sorted(counts, key=lambda c: (-counts[c], c))[:limit]
    keep = set(kept)
    near = {c: c if c in keep else min(kept, key=lambda k: sum((a - b) ** 2 for a, b in zip(c, k)))
            for c in counts}
    return [near[p] for p in screen]


def _frame_bytes(width: int, height: int, screen, delay: int) -> bytes:
    """A full frame of `screen`: its own colour table, no transparency, disposal 1 (kept)."""
    if any(p is None for p in screen):
        raise ValueError("the final screen leaves pixels undrawn")
    screen = reduce_colours(screen)
    colours = sorted(set(screen))
    bits = max(1, (len(colours) - 1).bit_length())
    index = {c: k for k, c in enumerate(colours)}
    table = b"".join(bytes(c) for c in colours) + b"\0\0\0" * ((1 << bits) - len(colours))
    min_size = max(2, bits)
    stream = lzw_encode(min_size, [index[p] for p in screen])
    chunks = b"".join(bytes([len(stream[k:k + 255])]) + stream[k:k + 255]
                      for k in range(0, len(stream), 255))
    gce = b"\x21\xF9\x04" + bytes([1 << 2]) + struct.pack("<H", delay) + b"\x00\x00"
    desc = b"\x2C" + struct.pack("<HHHHB", 0, 0, width, height, 0x80 | (bits - 1))
    return gce + desc + table + bytes([min_size]) + chunks + b"\x00"


def _with_delay(data: bytes, frame: dict, delay: int) -> bytes:
    """The bytes of `frame` (its control block included) with its delay set to `delay`."""
    start, end = frame["span"]
    block = bytearray(data[start:end])
    if block[:2] == b"\x21\xF9":
        block[4:6] = struct.pack("<H", delay)
    return bytes(block)


def first_is_final(data: bytes) -> bool:
    """Whether the first frame is the last screen (up to the colour reduction above)."""
    shots = screens(parse(data))
    return shots[0] == reduce_colours(shots[-1])


def still_first(data: bytes, hold: int = HOLD, start: int = START) -> bytes:
    """`data` with its finished screen as a first frame; unchanged when it already has one."""
    gif = parse(data)
    shots = screens(gif)
    if shots[0] == reduce_colours(shots[-1]):
        return data
    first = gif["frames"][0]
    still = _frame_bytes(gif["width"], gif["height"], shots[-1], hold)
    return (data[:gif["first"]] + still + _with_delay(data, first, start)
            + data[first["span"][1]:])


def main(argv: list[str]) -> int:
    for path in argv:
        with open(path, "rb") as fh:
            data = fh.read()
        new = still_first(data)
        if new == data:
            print(f"{path}: first frame already the finished screen")
            continue
        with open(path, "wb") as fh:
            fh.write(new)
        print(f"{path}: finished screen first ({len(data)} -> {len(new)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
