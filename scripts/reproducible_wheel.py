"""Rewrite a wheel so that its file modes do not depend on the builder's umask.

    python scripts/reproducible_wheel.py dist/<name>.whl

setuptools stamps every member of the wheel with SOURCE_DATE_EPOCH, but records each one's mode
as it finds it on disk: the checkout's files and the ones the build writes carry the builder's
umask, so a maintainer under umask 002 (the default for a user on Debian and Ubuntu) gets 0664
where the CI gets 0644, and a different wheel from the same commit. This sets the mode of every
member, the one field that differs, the way scripts/reproducible_sdist.py does for the sdist:
0755 when any execute bit is set, 0644 otherwise.

The mode lives only in the zip's central directory (the "external attributes" of each entry), so
the rewrite changes those four bytes per entry and nothing else: no member is decompressed or
recompressed, and the local headers, the data and the order are the bytes setuptools wrote.

It refuses, in one line and exit 1, an archive it cannot read entry by entry for certain: a zip
comment or anything after the end record, a ZIP64 or multi-disk archive, an entry that is not a
regular file (a link, a directory) or carries no Unix mode. It then checks that the rewritten
wheel holds the same names and the same bytes as the original, and refuses, in one line too, a
wheel that check cannot read back (a damaged member, an unknown compression method), or a file it
cannot read at all. Nothing is written unless every check passed. Stdlib only.
"""

from __future__ import annotations

import io
import stat
import struct
import sys
import zipfile

_EOCD = struct.Struct("<4s4H2LH")          # end of central directory record, 22 bytes
_CDH = struct.Struct("<4s6H3L5H2L")        # central directory file header, 46 bytes
_EOCD_SIG = b"PK\x05\x06"
_CDH_SIG = b"PK\x01\x02"
_ATTR_AT = 38                              # offset of "external file attributes" in a header


def _refuse(path: str, why: str) -> SystemExit:
    return SystemExit(f"reproducible_wheel: {path}: {why}")


def normal_mode(mode: int) -> int:
    """0755 or 0644 for a regular file, by its execute bits."""
    return stat.S_IFREG | (0o755 if mode & 0o111 else 0o644)


def normalised(path: str, data: bytes) -> bytes:
    """The wheel's bytes with every entry's mode normalised; SystemExit on anything unexpected."""
    if len(data) < _EOCD.size:
        raise _refuse(path, "too short to be a zip")
    sig, disk, cd_disk, n_disk, n_total, cd_size, cd_off, comment = \
        _EOCD.unpack_from(data, len(data) - _EOCD.size)
    if sig != _EOCD_SIG or comment:
        raise _refuse(path, "the end record is not the last 22 bytes (a zip comment, or trailing "
                            "data)")
    if disk or cd_disk or n_disk != n_total:
        raise _refuse(path, "a multi-disk archive")
    if 0xFFFF in (n_disk, n_total) or 0xFFFFFFFF in (cd_size, cd_off):
        raise _refuse(path, "a ZIP64 archive")
    if cd_off + cd_size != len(data) - _EOCD.size:
        raise _refuse(path, "the central directory does not end at the end record")

    out = bytearray(data)
    at = cd_off
    for _ in range(n_total):
        if at + _CDH.size > cd_off + cd_size:
            raise _refuse(path, "the central directory is shorter than its entry count")
        fields = _CDH.unpack_from(data, at)
        if fields[0] != _CDH_SIG:
            raise _refuse(path, f"no central directory header at offset {at}")
        name_len, extra_len, comment_len = fields[10], fields[11], fields[12]
        attr = fields[15]
        name = data[at + _CDH.size:at + _CDH.size + name_len].decode("utf-8", "replace")
        mode = attr >> 16
        if stat.S_IFMT(mode) != stat.S_IFREG:
            raise _refuse(path, f"{name}: not a regular file with a Unix mode "
                                f"(external attributes {attr:#010x})")
        struct.pack_into("<L", out, at + _ATTR_AT, (normal_mode(mode) << 16) | (attr & 0xFFFF))
        at += _CDH.size + name_len + extra_len + comment_len
    if at != cd_off + cd_size:
        raise _refuse(path, "the central directory holds more than its entry count")

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as before, \
                zipfile.ZipFile(io.BytesIO(out)) as after:
            old, new = before.infolist(), after.infolist()
            same = [i.filename for i in old] == [i.filename for i in new] and all(
                before.read(a) == after.read(b) for a, b in zip(old, new))
            modes = all(i.external_attr >> 16 == normal_mode(i.external_attr >> 16) for i in new)
    except Exception as e:
        # A damaged member (a bad CRC, a broken deflate stream, an unknown compression method):
        # refused like the rest, in one line, and nothing is written.
        why = " ".join(str(e).split())[:200]
        raise _refuse(path, f"cannot read it back as a zip ({type(e).__name__}: {why})") from None
    if not same:
        raise _refuse(path, "the rewrite changed the contents")
    if not modes:
        raise _refuse(path, "a mode was left as built")
    return bytes(out)


def normalise(path: str) -> None:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise _refuse(path, f"cannot read it ({e.strerror or e})") from None
    out = normalised(path, data)
    if out != data:
        with open(path, "wb") as fh:
            fh.write(out)


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python scripts/reproducible_wheel.py <wheel>...", file=sys.stderr)
        return 2
    for path in argv:
        normalise(path)
        print(f"reproducible_wheel: {path} modes normalised")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
