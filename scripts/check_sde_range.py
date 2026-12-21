"""Build the committed HEAD for real at the last SOURCE_DATE_EPOCH `make build` takes, and one past it.

    python scripts/check_sde_range.py [--python PYTHON] [--build-flags FLAGS] [--repo DIR]

`make build` takes a SOURCE_DATE_EPOCH from 1980 to 4294967295 (2106-02-07 06:28:15 UTC): the
wheel is a zip, whose dates end in 2107, and the sdist a gzip, whose header holds a 32-bit mtime.
The Makefile's tests run it with a stand-in `python` that only records its arguments, so they
cannot see a bound that the real build chain does not honour: 1.0.0rc7 took up to the zip's end
(4354819199) and, past the gzip's, built both artifacts and then died in the sdist's
normalisation. Here, in a fresh clone of HEAD each (`git clone --no-local`, as
scripts/check_reproducible.py does):

  - SOURCE_DATE_EPOCH=4294967295: `make build` must succeed, the sdist's gzip header and every
    member of it must carry that mtime, and every member of the wheel the zip date of that second;
  - SOURCE_DATE_EPOCH=4294967296: `make build` must fail with its one line and leave no dist/.

Exit 0 with one line when both hold, 1 with the reason otherwise. Only what is committed is built.
Needs git, make and the build chain (`pip install --require-hashes -r
.github/release-requirements.txt`). POSIX only, as `make build` is. Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

CEILING = 4294967295


def _make_build(repo: pathlib.Path, where: pathlib.Path, sde: int, python: str,
                flags: str) -> subprocess.CompletedProcess:
    clone = subprocess.run(["git", "clone", "-q", "--no-local", str(repo), str(where)],
                           capture_output=True, text=True, timeout=600)
    if clone.returncode:
        raise RuntimeError(f"git clone failed: {clone.stderr.strip()}")
    env = {**os.environ, "SOURCE_DATE_EPOCH": str(sde)}
    return subprocess.run(["make", "build", f"PYTHON={python}", f"BUILD_FLAGS={flags}"],
                          cwd=where, env=env, capture_output=True, text=True, timeout=600)


def check_stamps(dist: pathlib.Path, sde: int) -> list[str]:
    """What in `dist` does not carry `sde`: the gzip header and members of the sdist, the zip date
    of every member of the wheel. Empty when everything does."""
    wrong: list[str] = []
    sdists, wheels = sorted(dist.glob("*.tar.gz")), sorted(dist.glob("*.whl"))
    if len(sdists) != 1 or len(wheels) != 1:
        return [f"dist/ holds {[p.name for p in sorted(dist.iterdir())]}, not one sdist and one wheel"]
    raw = sdists[0].read_bytes()
    if raw[:2] != b"\x1f\x8b" or struct.unpack("<I", raw[4:8])[0] != sde:
        wrong.append(f"{sdists[0].name}: gzip header mtime is not {sde}")
    with tarfile.open(sdists[0], "r:gz") as tar:
        wrong += [f"{sdists[0].name}: {m.name}: mtime {m.mtime}" for m in tar.getmembers()
                  if m.mtime != sde]
    want = time.gmtime(sde)[:5]                 # a zip keeps seconds in steps of two
    with zipfile.ZipFile(wheels[0]) as zf:
        wrong += [f"{wheels[0].name}: {i.filename}: {i.date_time}" for i in zf.infolist()
                  if i.date_time[:5] != want]
    return wrong


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--build-flags", default="",
                    help="passed to make build as BUILD_FLAGS; write --build-flags=--no-isolation")
    ap.add_argument("--repo", type=pathlib.Path,
                    default=pathlib.Path(__file__).resolve().parent.parent)
    return ap.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if os.name != "posix":
        print("check_sde_range: make build is POSIX only", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="espilon-probe-sde-") as tmp:
        try:
            at = _make_build(args.repo, pathlib.Path(tmp) / "at", CEILING, args.python,
                             args.build_flags)
            past = _make_build(args.repo, pathlib.Path(tmp) / "past", CEILING + 1, args.python,
                               args.build_flags)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            print(f"check_sde_range: {e}", file=sys.stderr)
            return 1
        if at.returncode:
            tail = (at.stdout + at.stderr).strip().splitlines()[-5:]
            print(f"check_sde_range: make build at {CEILING} failed: " + " | ".join(tail),
                  file=sys.stderr)
            return 1
        wrong = check_stamps(pathlib.Path(tmp) / "at" / "dist", CEILING)
        for line in wrong[:10]:
            print(f"check_sde_range: at {CEILING}: {line}", file=sys.stderr)
        if wrong:
            return 1
        said = (f"SOURCE_DATE_EPOCH must be a unix time from 1980 to 2106 (what a zip and a gzip "
                f"header can hold), not '{CEILING + 1}'")
        if past.returncode == 0 or said not in past.stderr \
                or (pathlib.Path(tmp) / "past" / "dist").exists():
            tail = (past.stdout + past.stderr).strip().splitlines()[-5:]
            print(f"check_sde_range: make build at {CEILING + 1} was not refused before building: "
                  + " | ".join(tail), file=sys.stderr)
            return 1
    print(f"check_sde_range: make build builds at {CEILING} (2106-02-07) and refuses "
          f"{CEILING + 1} before building")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
