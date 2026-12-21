"""Every file under docs/ that is not text is listed in docs/MANIFEST.tsv as checked, without metadata.

The hardware validation images come from real test sessions, whose terminals and photos can show a
board's MAC address, a `/dev/serial/by-id` name, a user name, or (for a photo) a GPS position or an
author in its metadata. A text scan cannot read an image, so each one is checked by eye before it
is added, and docs/MANIFEST.tsv records that check against the file's sha256. This test walks the
WHOLE of docs/ and refuses:

  - a file that is not a known text type (by suffix: .md .txt .tsv .css .in .yml .yaml .json .js
    .html) and is not in the manifest, whatever its suffix (an .avif, a .heic, an .ico or a file
    with none is refused, not ignored);
  - a listed file whose bytes changed since its check, whose check is not `verified-no-identifier`,
    which is 200 KB or more (1 MB for a GIF: the terminal recordings), or which is missing;
  - a PNG with a text or EXIF chunk (tEXt, zTXt, iTXt, eXIf), a JPEG with an EXIF or XMP APP1, an
    IPTC APP13 or a COM segment: metadata a camera or a screenshot tool writes unasked;
  - a GIF with a comment or plain-text extension, an application extension other than the
    animation loop (NETSCAPE2.0, ANIMEXTS1.0), or bytes after its trailer;
  - a WOFF2 font (the site serves its own fonts) whose header does not describe the file, or that
    carries the optional extended metadata or private data block;
  - a listed file of a format it cannot walk to the end (only PNG, JPEG, GIF and WOFF2 are
    accepted).
"""

import hashlib
import pathlib
import struct

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
MANIFEST = DOCS / "MANIFEST.tsv"

TEXT_SUFFIXES = {".md", ".txt", ".tsv", ".css", ".in", ".yml", ".yaml", ".json", ".js", ".html"}
CHECK = "verified-no-identifier"
MAX_BYTES = 200_000
MAX_BYTES_BY_SUFFIX = {".gif": 1_000_000}          # a recording is frames, not one picture
LOOP_EXTENSIONS = {b"NETSCAPE2.0", b"ANIMEXTS1.0"}


def read_manifest(path):
    """{file relative to docs/: (sha256, bytes, check)}"""
    rows = {}
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]
    assert lines and lines[0].split("\t") == ["file", "sha256", "bytes", "source", "check"], \
        f"{path}: bad header"
    for line in lines[1:]:
        cols = line.split("\t")
        assert len(cols) == 5, f"{path}: bad row {line!r}"
        assert cols[0] not in rows, f"{path}: {cols[0]} listed twice"
        rows[cols[0]] = (cols[1], int(cols[2]), cols[4])
    return rows


def png_metadata(data):
    """The metadata chunk types of a PNG; raises when it is not a well-formed PNG."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    found, i = [], 8
    while i < len(data):
        if i + 8 > len(data):
            raise ValueError("truncated chunk")
        length, kind = struct.unpack(">I4s", data[i:i + 8])
        if kind in (b"tEXt", b"zTXt", b"iTXt", b"eXIf"):
            found.append(kind.decode())
        i += 12 + length
        if kind == b"IEND":
            return found
    raise ValueError("no IEND")


def jpeg_metadata(data):
    """EXIF, XMP, IPTC and comment segments of a JPEG; raises when the walk cannot complete."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    found, i = [], 2
    while i + 2 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("lost segment sync")
        marker = data[i + 1]
        if marker == 0xDA:                       # start of scan: no more metadata segments
            return found
        if i + 4 > len(data):
            raise ValueError("truncated segment")
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        body = data[i + 4:i + 2 + length]
        if marker == 0xE1 and body.startswith(b"Exif\x00"):
            found.append("EXIF")
        elif marker == 0xE1 and body.startswith(b"http://ns.adobe"):
            found.append("XMP")
        elif marker == 0xED:
            found.append("APP13 (IPTC)")
        elif marker == 0xFE:
            found.append("COM")
        i += 2 + length
    raise ValueError("no start of scan")


def woff2_metadata(data):
    """The optional blocks of a WOFF2 file that can carry anything: the extended metadata (XML) and
    the private data. The header is read as the format defines it (big-endian, 48 bytes); a file
    whose signature or declared length does not match its bytes is not a WOFF2 this can vouch for."""
    if len(data) < 48 or data[:4] != b"wOF2":
        raise ValueError("not a WOFF2 file")
    length = struct.unpack(">I", data[8:12])[0]
    if length != len(data):
        raise ValueError(f"WOFF2 header says {length} bytes, the file has {len(data)}")
    meta_off, meta_len, _, priv_off, priv_len = struct.unpack(">5I", data[28:48])
    found = []
    if meta_len or meta_off:
        found.append("extended metadata block")
    if priv_len or priv_off:
        found.append("private data block")
    return found


def gif_metadata(data):
    """Comment, plain-text and unknown application extensions of a GIF, and bytes after it ends.

    The whole block structure is walked: a GIF that cannot be read to its trailer raises, so an
    extension hidden behind a malformed block is never passed over.
    """
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("not a GIF")

    def need(i, n):
        if i + n > len(data):
            raise ValueError("truncated GIF")

    def sub_blocks(i):
        """The concatenated data of the sub-blocks starting at i, and the index after them."""
        body = b""
        while True:
            need(i, 1)
            size = data[i]
            i += 1
            if size == 0:
                return body, i
            need(i, size)
            body += data[i:i + size]
            i += size

    need(6, 7)
    flags, i = data[10], 13
    if flags & 0x80:                                 # global colour table
        i += 3 * (2 << (flags & 7))
    found = []
    while True:
        need(i, 1)
        kind = data[i]
        if kind == 0x3B:                             # trailer
            if i + 1 != len(data):
                found.append(f"{len(data) - i - 1} byte(s) after the trailer")
            return found
        if kind == 0x2C:                             # image descriptor
            need(i, 10)
            flags, i = data[i + 9], i + 10
            if flags & 0x80:                         # local colour table
                i += 3 * (2 << (flags & 7))
            need(i, 1)
            _, i = sub_blocks(i + 1)                 # LZW minimum code size, then the image data
        elif kind == 0x21:                           # extension
            need(i, 2)
            label = data[i + 1]
            body, i = sub_blocks(i + 2)
            if label == 0xF9:                        # graphic control: delay, transparency
                continue
            if label == 0xFE:
                found.append("comment extension")
            elif label == 0x01:
                found.append("plain text extension")
            elif label == 0xFF:
                if body[:11] not in LOOP_EXTENSIONS:
                    found.append(f"application extension {body[:11]!r}")
            else:
                raise ValueError(f"unknown GIF extension 0x{label:02x}")
        else:
            raise ValueError(f"unknown GIF block 0x{kind:02x}")


def problems(docs, manifest_path):
    out = []
    rows = read_manifest(manifest_path) if manifest_path.is_file() else {}
    for f in sorted(p for p in docs.rglob("*") if p.is_file()):
        rel = f.relative_to(docs).as_posix()
        if f == manifest_path or f.suffix.lower() in TEXT_SUFFIXES:
            continue
        if rel not in rows:
            out.append(f"{rel}: not text and not in the manifest")
            continue
        data = f.read_bytes()
        sha, size, check = rows[rel]
        if hashlib.sha256(data).hexdigest() != sha or len(data) != size:
            out.append(f"{rel}: changed since it was checked (sha256 or size differs)")
        if check != CHECK:
            out.append(f"{rel}: check is {check!r}, not {CHECK!r}")
        suffix = f.suffix.lower()
        limit = MAX_BYTES_BY_SUFFIX.get(suffix, MAX_BYTES)
        if len(data) >= limit:
            out.append(f"{rel}: {len(data)} bytes, recompress below {limit}")
        try:
            if suffix == ".png":
                meta = png_metadata(data)
            elif suffix in (".jpg", ".jpeg"):
                meta = jpeg_metadata(data)
            elif suffix == ".gif":
                meta = gif_metadata(data)
            elif suffix == ".woff2":
                meta = woff2_metadata(data)
            else:
                raise ValueError(f"{suffix or 'no suffix'} cannot be inspected for metadata; "
                                 "use PNG, JPEG, GIF or WOFF2")
        except ValueError as e:
            out.append(f"{rel}: {e}")
            continue
        if meta:
            out.append(f"{rel}: carries metadata {meta}: strip it")
    for rel in rows:
        if not (docs / rel).is_file():
            out.append(f"{rel}: listed in the manifest but missing")
    return out


def test_every_file_under_docs_is_text_or_checked_and_clean():
    assert MANIFEST.is_file()
    bad = problems(DOCS, MANIFEST)
    assert not bad, "\n".join(bad)


def test_the_validation_page_shows_the_listed_images():
    page = (DOCS / "hardware" / "validation.md").read_text(encoding="utf-8")
    listed = [r for r in read_manifest(MANIFEST) if r.startswith("hardware/validation/")]
    assert listed
    missing = [r for r in listed if r[len("hardware/"):] not in page]
    assert not missing, f"listed but not shown on docs/hardware/validation.md: {missing}"


def _png(chunks=()):
    def chunk(kind, body):
        return struct.pack(">I4s", len(body), kind) + body + b"\0\0\0\0"
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"\0" * 13)
            + b"".join(chunk(k, b) for k, b in chunks) + chunk(b"IEND", b""))


def _jpeg(*segments):
    return b"\xff\xd8" + b"".join(b"\xff" + bytes([m]) + struct.pack(">H", len(b) + 2) + b
                                  for m, b in segments) + b"\xff\xda"


def _setup(tmp_path, files, rows):
    docs = tmp_path / "docs"
    (docs / "hardware").mkdir(parents=True)
    for rel, data in files.items():
        (docs / rel).parent.mkdir(parents=True, exist_ok=True)
        (docs / rel).write_bytes(data)
    lines = ["file\tsha256\tbytes\tsource\tcheck"]
    for rel, data, check in rows:
        lines.append(f"{rel}\t{hashlib.sha256(data).hexdigest()}\t{len(data)}\tx\t{check}")
    (docs / "MANIFEST.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return docs, docs / "MANIFEST.tsv"


def test_a_clean_listed_image_and_text_pass(tmp_path):
    good = _png()
    docs, man = _setup(tmp_path, {"hardware/a.png": good, "index.md": b"# hi\n"},
                       [("hardware/a.png", good, CHECK)])
    assert problems(docs, man) == []


JPEG_COM = _jpeg((0xFE, b"user@bench-laptop"))
JPEG_IPTC = _jpeg((0xED, b"Photoshop 3.0\x00"))
JPEG_EXIF = _jpeg((0xE1, b"Exif\x00\x00GPS"))
JPEG_CLEAN = _jpeg((0xE0, b"JFIF\x00\x01"))


@pytest.mark.parametrize("files,rows,expect", [
    ({"hardware/a.png": _png()}, [], "not in the manifest"),
    ({"assets/logo.png": _png()}, [], "not in the manifest"),           # outside hardware/
    ({"hardware/shot.avif": b"\0\0\0\x1cftypavif"}, [], "not in the manifest"),
    ({"hardware/bench.heic": b"\0\0\0\x18ftypheic"}, [], "not in the manifest"),
    ({"x.ico": b"\0\0\1\0"}, [], "not in the manifest"),
    ({"blob": b"\0"}, [], "not in the manifest"),                       # no suffix at all
    ({"hardware/a.png": _png()}, [("hardware/a.png", _png([(b"tEXt", b"x")]), CHECK)], "changed"),
    ({"hardware/a.png": _png()}, [("hardware/a.png", _png(), "todo")], "check is"),
    ({}, [("hardware/a.png", _png(), CHECK)], "missing"),
    ({"hardware/a.png": _png([(b"tEXt", b"Author\0x")])},
     [("hardware/a.png", _png([(b"tEXt", b"Author\0x")]), CHECK)], "metadata"),
    ({"hardware/a.png": b"not a png"}, [("hardware/a.png", b"not a png", CHECK)], "not a PNG"),
    ({"hardware/a.webp": b"RIFF"}, [("hardware/a.webp", b"RIFF", CHECK)], "cannot be inspected"),
    ({"hardware/c.jpg": JPEG_COM}, [("hardware/c.jpg", JPEG_COM, CHECK)], "COM"),
    ({"hardware/d.jpg": JPEG_IPTC}, [("hardware/d.jpg", JPEG_IPTC, CHECK)], "APP13"),
    ({"hardware/e.jpg": JPEG_EXIF}, [("hardware/e.jpg", JPEG_EXIF, CHECK)], "EXIF"),
    ({"hardware/big.png": _png([(b"IDAT", b"\0" * MAX_BYTES)])},
     [("hardware/big.png", _png([(b"IDAT", b"\0" * MAX_BYTES)]), CHECK)], "recompress"),
])
def test_each_defect_is_refused(tmp_path, files, rows, expect):
    bad = problems(*_setup(tmp_path, files, rows))
    assert any(expect in b for b in bad), bad


def test_a_clean_jpeg_passes(tmp_path):
    docs, man = _setup(tmp_path, {"hardware/f.jpg": JPEG_CLEAN},
                       [("hardware/f.jpg", JPEG_CLEAN, CHECK)])
    assert problems(docs, man) == []


def _gif(*blocks, trailer=b";"):
    """A GIF89a with no global colour table, then the given raw blocks."""
    return b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0) + b"".join(blocks) + trailer


def _ext(label, *chunks):
    return b"!" + bytes([label]) + b"".join(bytes([len(c)]) + c for c in chunks) + b"\0"


GIF_IMAGE = b"," + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\x02\x02\x44\x01\x00"
GIF_LOOP = _ext(0xFF, b"NETSCAPE2.0", b"\x01\x00\x00")
GIF_DELAY = _ext(0xF9, b"\x00\x0a\x00\x00")
GIF_CLEAN = _gif(GIF_LOOP, GIF_DELAY, GIF_IMAGE, GIF_DELAY, GIF_IMAGE)


@pytest.mark.parametrize("gif,expect", [
    (_gif(GIF_IMAGE, _ext(0xFE, b"recorded by user@bench-laptop")), "comment"),
    (_gif(_ext(0x01, b"\0" * 12, b"hello"), GIF_IMAGE), "plain text"),
    (_gif(_ext(0xFF, b"XMP DataXMP", b"<x:xmpmeta/>"), GIF_IMAGE), "application extension"),
    (_gif(GIF_IMAGE, trailer=b";user@bench-laptop"), "after the trailer"),
    (_gif(GIF_IMAGE, trailer=b""), "truncated"),
    (_gif(GIF_IMAGE[:-1], trailer=b""), "truncated"),
    (_gif(b"!\x77\0", GIF_IMAGE), "unknown GIF extension"),
    (_gif(b"\x00", GIF_IMAGE), "unknown GIF block"),
    (b"GIF90a" + GIF_CLEAN[6:], "not a GIF"),
])
def test_a_gif_with_metadata_or_unreadable_is_refused(tmp_path, gif, expect):
    bad = problems(*_setup(tmp_path, {"assets/a.gif": gif}, [("assets/a.gif", gif, CHECK)]))
    assert any(expect in b for b in bad), bad


def test_a_clean_gif_passes_and_its_limit_is_1_mb(tmp_path):
    docs, man = _setup(tmp_path, {"assets/a.gif": GIF_CLEAN}, [("assets/a.gif", GIF_CLEAN, CHECK)])
    assert problems(docs, man) == []
    big = _gif(*[GIF_DELAY + GIF_IMAGE] * 15_000)
    assert 200_000 < len(big) < 1_000_000
    docs, man = _setup(tmp_path / "b", {"assets/a.gif": big}, [("assets/a.gif", big, CHECK)])
    assert problems(docs, man) == []
    bigger = _gif(*[GIF_DELAY + GIF_IMAGE] * 50_000)
    docs, man = _setup(tmp_path / "c", {"assets/a.gif": bigger}, [("assets/a.gif", bigger, CHECK)])
    assert any("recompress below 1000000" in b for b in problems(docs, man))


def test_the_real_recordings_walk_to_their_trailer():
    gifs = sorted((DOCS / "assets" / "demos").glob("*.gif"))
    assert gifs
    for g in gifs:
        assert gif_metadata(g.read_bytes()) == [], g.name


def _woff2(meta=(0, 0), priv=(0, 0), extra=b"", length=None):
    body = b"\0" * 16 + extra
    size = 48 + len(body)
    head = (b"wOF2" + b"\0\x01\0\0" + struct.pack(">I", size if length is None else length)
            + b"\0" * 16 + struct.pack(">5I", meta[0], meta[1], 0, priv[0], priv[1]))
    return head + body


@pytest.mark.parametrize("font,expect", [
    (_woff2(meta=(64, 10)), "extended metadata"),
    (_woff2(priv=(64, 4)), "private data"),
    (_woff2(length=999), "header says 999"),
    (b"wOFF" + _woff2()[4:], "not a WOFF2"),
])
def test_a_font_with_metadata_or_unreadable_is_refused(tmp_path, font, expect):
    bad = problems(*_setup(tmp_path, {"assets/f.woff2": font}, [("assets/f.woff2", font, CHECK)]))
    assert any(expect in b for b in bad), bad


def test_a_clean_font_passes_and_the_real_fonts_are_clean(tmp_path):
    font = _woff2()
    assert problems(*_setup(tmp_path, {"assets/f.woff2": font}, [("assets/f.woff2", font, CHECK)])) == []
    fonts = sorted((DOCS / "assets" / "fonts").glob("*.woff2"))
    assert fonts
    for f in fonts:
        assert woff2_metadata(f.read_bytes()) == [], f.name
