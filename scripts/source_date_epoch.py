"""Print the SOURCE_DATE_EPOCH of a build: the commit time of the last commit that changed a file
the wheel is built from.

    SOURCE_DATE_EPOCH=$(python scripts/source_date_epoch.py) python -m build ...

setuptools stamps every member of the wheel with SOURCE_DATE_EPOCH, and
scripts/reproducible_sdist.py the sdist. Taken from the last commit of all (`git log -1`), it
changed with every commit, a docs-only one included, and with it the zip headers of the wheel: a
wheel tested on one commit could not be the one released from the next. Taken from the last commit
that touched WHEEL_INPUTS, a commit that changes only the docs, the tests or the tooling gives the
same wheel bytes, and no commit date is ever edited to get them.

Refused, in one line on stderr and exit 1, where that commit cannot be known: outside a git
checkout, in a checkout git refuses to read (owned by another user), and in a shallow clone, whose
oldest commit seems to add every file and would give its own time instead. A release build then fails rather than take another time. Stdlib only.
"""

from __future__ import annotations

import subprocess
import sys

# What the wheel is made of: the package, its metadata (version included, read from the package),
# the long description and the licence; MANIFEST.in because setuptools reads it for package data.
WHEEL_INPUTS = ("src", "pyproject.toml", "README.md", "LICENSE", "MANIFEST.in")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                          timeout=60).stdout.strip()


def source_date_epoch() -> int:
    """The commit time; RuntimeError with the reason when it cannot be known."""
    try:
        inside = _git("rev-parse", "--is-inside-work-tree")
    except subprocess.CalledProcessError as e:
        if "dubious ownership" in (e.stderr or ""):
            raise RuntimeError("git refuses this checkout, owned by another user (dubious "
                               "ownership): build as its owner, or mark it safe with git config "
                               "--global --add safe.directory <path>") from None
        inside = ""
    except (OSError, subprocess.SubprocessError):
        inside = ""
    if inside != "true":
        raise RuntimeError("not a git checkout: set SOURCE_DATE_EPOCH yourself (from an sdist, "
                           "the time of the release it came from)")
    if _git("rev-parse", "--is-shallow-repository") == "true":
        raise RuntimeError("a shallow clone cannot tell which commit last changed the wheel's "
                           "inputs: fetch the whole history (git fetch --unshallow, or "
                           "fetch-depth: 0)")
    top = _git("rev-parse", "--show-toplevel")
    stamp = _git("-C", top, "log", "-1", "--format=%ct", "--", *WHEEL_INPUTS)
    if not stamp.isdigit():
        raise RuntimeError(f"no commit touches {', '.join(WHEEL_INPUTS)}")
    return int(stamp)


def main() -> int:
    try:
        print(source_date_epoch())
    except RuntimeError as e:
        print(f"source_date_epoch: {e}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError) as e:
        print(f"source_date_epoch: git failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
