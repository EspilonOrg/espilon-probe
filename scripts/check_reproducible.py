"""Build the committed HEAD twice, under umask 022 and under umask 0002, and compare the bytes.

    python scripts/check_reproducible.py [--python PYTHON] [--build-flags FLAGS] [--repo DIR]

`make build` promises that the same commit gives the same wheel and sdist, whoever builds it. The
umask is the setting that differs most often between two honest builders: the CI and most
accounts have 022, a user on Debian or Ubuntu has 002, and the files of a checkout, and the ones
the build writes, carry it. Each build here runs `make build` in its own fresh clone of HEAD
(`git clone --no-local`, the whole history, which scripts/source_date_epoch.py needs) made under
its own umask, so the checkout's modes differ as they would between those two builders.

Exit 0 when both dist/ directories hold the same file names with the same sha256, printed; exit 1
with one line per difference otherwise, or when a build fails. Only what is committed is built:
uncommitted changes are not part of what a release would build either. Needs git and the build
chain (`pip install --require-hashes -r .github/release-requirements.txt`). POSIX only (umask).
Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import subprocess
import sys
import tempfile

UMASKS = (0o022, 0o002)


def _sums(dist: pathlib.Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(dist.iterdir()) if p.is_file()}


def build(repo: pathlib.Path, where: pathlib.Path, umask: int, python: str,
          flags: str) -> dict[str, str]:
    """Clone `repo` into `where` and run `make build` there, both under `umask`."""
    run = dict(capture_output=True, text=True, umask=umask, timeout=600)
    clone = subprocess.run(["git", "clone", "-q", "--no-local", str(repo), str(where)], **run)
    if clone.returncode:
        raise RuntimeError(f"git clone under umask {umask:04o} failed: {clone.stderr.strip()}")
    env = {k: v for k, v in os.environ.items() if k != "SOURCE_DATE_EPOCH"}
    made = subprocess.run(["make", "build", f"PYTHON={python}", f"BUILD_FLAGS={flags}"],
                          cwd=where, env=env, **run)
    if made.returncode:
        tail = (made.stdout + made.stderr).strip().splitlines()[-5:]
        raise RuntimeError(f"make build under umask {umask:04o} failed: " + " | ".join(tail))
    return _sums(where / "dist")


def compare(a: dict[str, str], b: dict[str, str]) -> list[str]:
    """One line per difference between two {name: sha256} maps; empty when they are equal."""
    (ua, ub) = (f"umask {m:04o}" for m in UMASKS)
    diffs = [f"{n}: only under {ua if n in a else ub}" for n in sorted(a.keys() ^ b.keys())]
    diffs += [f"{n}: {a[n]} under {ua}, {b[n]} under {ub}"
              for n in sorted(a.keys() & b.keys()) if a[n] != b[n]]
    if not a and not b:
        diffs.append("neither build left anything in dist/")
    return diffs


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
        print("check_reproducible: needs a POSIX umask", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="espilon-probe-repro-") as tmp:
        try:
            a, b = [build(args.repo, pathlib.Path(tmp) / f"umask{m:04o}", m, args.python,
                          args.build_flags) for m in UMASKS]
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            print(f"check_reproducible: {e}", file=sys.stderr)
            return 1
    diffs = compare(a, b)
    for line in diffs:
        print(f"check_reproducible: differs: {line}", file=sys.stderr)
    if diffs:
        return 1
    for name, digest in a.items():
        print(f"{digest}  {name}")
    print(f"check_reproducible: make build gives the same bytes under umask "
          f"{' and '.join(f'{m:04o}' for m in UMASKS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
