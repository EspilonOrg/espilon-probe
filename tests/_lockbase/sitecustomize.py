"""Test-only: point the device locks of every bridge the suite starts at a directory of the suite.

tests/conftest.py puts this directory first on the PYTHONPATH of every child process and names
the directory in PROBE_TEST_LOCK_BASE. A child that imports espilon_probe.bridges.cli then gets
that directory as LOCK_BASE, so no bridge of the suite ever touches the real
/tmp/espilon-probe-<uid>-locks of the developer, whose own bridges (a real board on this machine)
lock there. Nothing in the package reads this variable: only this file, which ships nowhere.

This file shadows the interpreter's own sitecustomize, so it runs that one too.
"""

import os
import sys

_BASE = os.environ.get("PROBE_TEST_LOCK_BASE")
_MODULE = "espilon_probe.bridges.cli"


class _LockBaseHook:
    """A finder that loads the bridge CLI module as usual, then sets its LOCK_BASE."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        if name != _MODULE or not _BASE:
            return None
        import importlib.machinery
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return spec
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            module.LOCK_BASE = _BASE

        spec.loader.exec_module = exec_module
        return spec


if _BASE:
    sys.meta_path.insert(0, _LockBaseHook)


def _chain() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    for folder in sys.path:
        candidate = os.path.join(folder or os.curdir, "sitecustomize.py")
        if os.path.abspath(folder or os.curdir) == here or not os.path.isfile(candidate):
            continue
        import importlib.util
        spec = importlib.util.spec_from_file_location("_shadowed_sitecustomize", candidate)
        if spec is not None and spec.loader is not None:
            try:
                spec.loader.exec_module(importlib.util.module_from_spec(spec))
            except Exception:
                pass
        return


_chain()
