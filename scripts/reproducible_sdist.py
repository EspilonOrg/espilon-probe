"""Rewrite an sdist so that the same commit always gives the same bytes.

    SOURCE_DATE_EPOCH=<unix time> python scripts/reproducible_sdist.py dist/<name>.tar.gz

setuptools already writes a reproducible wheel when SOURCE_DATE_EPOCH is set, but not the sdist:
each build stamps the gzip header and the generated entries (PKG-INFO, the directories) with the
time of the build, every file with the time of the checkout, and every entry with the builder's
uid and user name. This rewrites the archive in place, members and contents untouched and in the
same order, with only those fields normalised:

  - mtime: SOURCE_DATE_EPOCH (the time of the last commit that changed a wheel input, in CI and
    `make build`: scripts/source_date_epoch.py);
  - uid, gid 0, no user or group name;
  - mode: 0755 for directories and executables, 0644 for the rest (the checkout's umask is not
    part of the source);
  - the gzip header: mtime SOURCE_DATE_EPOCH, no file name.

It refuses an archive holding anything but regular files and directories, and checks that the
rewrite holds the same names and the same bytes as the original. Stdlib only.
"""

from __future__ import annotations

import gzip
import io
import os
import sys
import tarfile


# The last second a gzip header's 32-bit mtime can hold (2106-02-07 06:28:15 UTC).
GZIP_MTIME_MAX = 4294967295


def epoch() -> int:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "")
    if not raw.isdigit():
        raise SystemExit("reproducible_sdist: SOURCE_DATE_EPOCH must be set to a unix time "
                         "(make build sets it from scripts/source_date_epoch.py)")
    if int(raw) > GZIP_MTIME_MAX:
        raise SystemExit(f"reproducible_sdist: SOURCE_DATE_EPOCH {raw} is past what a gzip header "
                         f"can hold ({GZIP_MTIME_MAX}, 2106-02-07)")
    return int(raw)


def normalise(path: str, mtime: int) -> None:
    members = []
    with tarfile.open(path, "r:gz") as src:
        for m in src.getmembers():
            if not (m.isreg() or m.isdir()):
                raise SystemExit(f"reproducible_sdist: {m.name}: not a file or a directory")
            data = src.extractfile(m).read() if m.isreg() else None
            members.append((m, data))

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as dst:
        for m, data in members:
            info = tarfile.TarInfo(m.name)
            info.type = m.type
            info.mtime = mtime
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o755 if (m.isdir() or m.mode & 0o111) else 0o644
            if data is None:
                dst.addfile(info)
            else:
                info.size = len(data)
                dst.addfile(info, io.BytesIO(data))

    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=mtime, compresslevel=9) as gz:
        gz.write(raw.getvalue())

    with tarfile.open(fileobj=io.BytesIO(out.getvalue()), mode="r:gz") as check:
        got = [(m.name, check.extractfile(m).read() if m.isreg() else None)
               for m in check.getmembers()]
    if got != [(m.name, data) for m, data in members]:
        raise SystemExit(f"reproducible_sdist: {path}: the rewrite changed the contents")
    with open(path, "wb") as fh:
        fh.write(out.getvalue())


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: SOURCE_DATE_EPOCH=N python scripts/reproducible_sdist.py <sdist.tar.gz>...",
              file=sys.stderr)
        return 2
    mtime = epoch()
    for path in argv:
        normalise(path, mtime)
        print(f"reproducible_sdist: {path} normalised to mtime {mtime}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
