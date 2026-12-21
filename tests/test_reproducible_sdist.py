"""scripts/reproducible_sdist.py: same source, same sdist bytes, contents untouched."""

import gzip
import importlib.util
import io
import pathlib
import tarfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("reproducible_sdist",
                                               ROOT / "scripts" / "reproducible_sdist.py")
rs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rs)

FILES = [("pkg-1.0", None, 0o775), ("pkg-1.0/PKG-INFO", b"Name: pkg\n", 0o664),
         ("pkg-1.0/run.sh", b"#!/bin/sh\n", 0o775), ("pkg-1.0/src/a.py", b"x = 1\n", 0o600)]


def _sdist(path, mtime, uid, links=False):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        for name, data, mode in FILES:
            info = tarfile.TarInfo(name)
            info.mtime, info.uid, info.uname, info.mode = mtime, uid, f"user{uid}", mode
            if data is None:
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            else:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        if links:
            info = tarfile.TarInfo("pkg-1.0/link")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tf.addfile(info)
    with open(path, "wb") as fh, gzip.GzipFile(filename=str(path), mode="wb", fileobj=fh,
                                               mtime=mtime) as gz:
        gz.write(raw.getvalue())
    return str(path)


def test_two_builds_of_the_same_source_give_the_same_bytes(tmp_path):
    a = _sdist(tmp_path / "a.tar.gz", mtime=1_800_000_000, uid=1000)
    b = _sdist(tmp_path / "b.tar.gz", mtime=1_800_000_777, uid=1001)
    assert pathlib.Path(a).read_bytes() != pathlib.Path(b).read_bytes()
    rs.normalise(a, 1_700_000_000)
    rs.normalise(b, 1_700_000_000)
    assert pathlib.Path(a).read_bytes() == pathlib.Path(b).read_bytes()
    with tarfile.open(a) as tf:
        got = {m.name: (m.mtime, m.uid, m.uname, oct(m.mode)) for m in tf.getmembers()}
        assert tf.extractfile("pkg-1.0/src/a.py").read() == b"x = 1\n"
    assert got == {"pkg-1.0": (1_700_000_000, 0, "", "0o755"),
                   "pkg-1.0/PKG-INFO": (1_700_000_000, 0, "", "0o644"),
                   "pkg-1.0/run.sh": (1_700_000_000, 0, "", "0o755"),
                   "pkg-1.0/src/a.py": (1_700_000_000, 0, "", "0o644")}
    assert pathlib.Path(a).read_bytes()[4:8] == (1_700_000_000).to_bytes(4, "little")  # gzip


def test_a_link_in_the_sdist_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="not a file or a directory"):
        rs.normalise(_sdist(tmp_path / "l.tar.gz", 1, 0, links=True), 1)


def test_no_source_date_epoch_is_refused(monkeypatch):
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    with pytest.raises(SystemExit, match="SOURCE_DATE_EPOCH"):
        rs.epoch()
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "yesterday")
    with pytest.raises(SystemExit):
        rs.epoch()
