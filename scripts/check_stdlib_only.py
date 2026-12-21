"""Import every module of espilon_probe while only the standard library can be imported.

    python -I -S scripts/check_stdlib_only.py <import-root>

<import-root> is the directory that holds the `espilon_probe` package: `src` for the source tree,
the site-packages of a venv for an installed wheel. Run it with `-I -S`: no user site, no
PYTHONPATH, no `.pth` file, so nothing outside the standard library is loaded before the check
starts, and the check refuses to run if something was.

The client core promises stdlib only; the optional extras (`[hci]` pulls bleak, `[ftdi]` pulls
pyftdi) are imported lazily, inside the one medium that needs them, never at module import. This
check makes that promise structural:

  - an import finder placed first on `sys.meta_path` refuses any top-level name outside
    `sys.stdlib_module_names`, and RECORDS the attempt, so an optional import wrapped in
    `try/except ImportError` still fails the check rather than passing quietly;
  - every `.py` file of the package is imported, found by walking the directory, so a module no
    other module imports is covered too;
  - afterwards no top-level module outside the stdlib may sit in `sys.modules`;
  - `espilon_probe` must come from <import-root>, so the check cannot pass on another copy.

Exit 0 with one summary line; exit 1 naming every offender; exit 2 on bad usage. Stdlib only.
"""

from __future__ import annotations

import importlib
import importlib.abc
import os
import sys

PACKAGE = "espilon_probe"
# `__main__` is this script itself, the one non-stdlib name every interpreter starts with.
ALLOWED = frozenset(sys.stdlib_module_names) | {PACKAGE, "__main__"}


def _top(name: str) -> str:
    return name.partition(".")[0]


_STDLIB = os.path.realpath(os.path.dirname(os.__file__))
_IMPORTLIB = os.path.realpath(os.path.dirname(importlib.__file__))


def _file(frame) -> str:
    fn = frame.f_code.co_filename
    return fn if fn.startswith("<") else os.path.realpath(fn)


def _is_machinery(frame) -> bool:
    """A frame of the import system itself: frozen importlib, or the `importlib` package."""
    fn = _file(frame)
    return fn.startswith("<frozen ") or fn.startswith(_IMPORTLIB + os.sep)


def _is_stdlib_file(path: str, root: str) -> bool:
    """True only for a file positively inside the stdlib directory and outside any install tree."""
    if not path.startswith(_STDLIB + os.sep) or path.startswith(root + os.sep):
        return False
    parts = path.split(os.sep)
    return "site-packages" not in parts and "dist-packages" not in parts


def blame(frame, root: str) -> str | None:
    """Who asked for an import, from the frame of the finder's caller; None when it is the stdlib's
    own probe.

    The importer is the first frame outside the import machinery. Not the stdlib: blame it. The
    stdlib: follow its callers. A stdlib module executing its own body was reached through the
    import machinery: its probe is its own (Python 3.10's `copy` tries `org.python.core` for
    Jython, under a try/except). Reached instead by a direct call from code that is not the stdlib
    (`pkgutil.resolve_name("yaml")` from a module of ours), blame that caller. Anything that cannot
    be placed is blamed, so a doubt fails the check rather than passing it."""
    while frame is not None and _is_machinery(frame):
        frame = frame.f_back
    if frame is None:
        return "unknown"
    importer = _file(frame)
    if not _is_stdlib_file(importer, root):
        return importer
    while frame is not None and not _is_machinery(frame) and _is_stdlib_file(_file(frame), root):
        frame = frame.f_back
    if frame is not None and _is_machinery(frame):
        return None
    caller = _file(frame) if frame is not None else "unknown"
    return f"{caller} via {importer}"


class RefuseNonStdlib(importlib.abc.MetaPathFinder):
    """First on `sys.meta_path`: raise on any import outside the stdlib, and remember it.

    Every such import is refused. It is RECORDED, and fails the check, unless `blame` finds it is
    positively the stdlib's own probe."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.refused: list[str] = []

    def find_spec(self, fullname, path=None, target=None):
        if _top(fullname) not in ALLOWED:
            culprit = blame(sys._getframe(1), self.root)
            if culprit is not None:
                self.refused.append(f"{fullname} (from {culprit})")
            raise ImportError(f"stdlib-only check: {fullname!r} is not in the standard library")
        return None                                  # let the ordinary finders resolve it


def module_names(root: str) -> list[str]:
    """Every module of the package under `root`, by walking its files (not its imports)."""
    names = []
    base = os.path.join(root, PACKAGE)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        rel = os.path.relpath(dirpath, root).split(os.sep)
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            stem = fn[:-3]
            names.append(".".join(rel if stem == "__init__" else rel + [stem]))
    return names


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -I -S scripts/check_stdlib_only.py <import-root>", file=sys.stderr)
        return 2
    root = os.path.realpath(argv[0])
    if not os.path.isfile(os.path.join(root, PACKAGE, "__init__.py")):
        print(f"stdlib-only: no {PACKAGE} package under {root}", file=sys.stderr)
        return 2

    early = sorted(n for n in sys.modules if _top(n) not in ALLOWED)
    if early:
        print(f"stdlib-only: refused to start, already loaded: {', '.join(early)} "
              "(run with python -I -S)", file=sys.stderr)
        return 1

    finder = RefuseNonStdlib(root)
    sys.meta_path.insert(0, finder)
    sys.path.insert(0, root)
    names = module_names(root)
    failed = []
    for name in names:
        try:
            importlib.import_module(name)
        except BaseException as e:                   # a SystemExit at import is a failure too
            failed.append(f"{name}: {type(e).__name__}: {e}")

    problems = []
    origin = os.path.realpath(getattr(sys.modules.get(PACKAGE), "__file__", "") or "")
    if not origin.startswith(os.path.join(root, PACKAGE) + os.sep):
        problems.append(f"{PACKAGE} was imported from {origin or 'nowhere'}, not from {root}")
    if finder.refused:
        problems.append("non-stdlib import attempted: " + ", ".join(sorted(set(finder.refused))))
    loaded = sorted({_top(n) for n in sys.modules if _top(n) not in ALLOWED})
    if loaded:
        problems.append("non-stdlib module loaded: " + ", ".join(loaded))
    problems += [f"import failed: {f}" for f in failed]
    if not names:
        problems.append("no module found to import")

    if problems:
        for p in problems:
            print(f"stdlib-only: FAIL {p}", file=sys.stderr)
        return 1
    print(f"stdlib-only: {len(names)} module(s) of {PACKAGE} imported from {root}, "
          "nothing outside the standard library")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
