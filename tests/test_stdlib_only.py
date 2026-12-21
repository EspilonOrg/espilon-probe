"""The client core imports the standard library only: every module, under a refusing finder.

`scripts/check_stdlib_only.py` imports each `.py` file of `espilon_probe` in a `python -I -S`
interpreter whose first import finder refuses any name outside `sys.stdlib_module_names`. The CI
`package` job runs the same script against the installed wheel (`scripts/smoke_wheel.py`); here it
runs against the source tree, and against planted copies that prove the check goes red.
"""

import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
SCRIPT = ROOT / "scripts" / "check_stdlib_only.py"


def _check(root, *pre):
    """Run the check on `root` in a clean `-I -S` interpreter; `pre` is code run before it."""
    if pre:
        code = "\n".join(pre) + (f"\nimport runpy, sys\nsys.argv = ['x', {str(root)!r}]\n"
                                 f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')")
        argv = [sys.executable, "-I", "-S", "-c", code]
    else:
        argv = [sys.executable, "-I", "-S", str(SCRIPT), str(root)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=str(ROOT))


def _planted(tmp_path, name, body):
    root = tmp_path / "root"
    shutil.copytree(SRC / "espilon_probe", root / "espilon_probe",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (root / "espilon_probe" / name).write_text(body, encoding="utf-8")
    return root


def test_every_core_module_imports_with_the_stdlib_only():
    r = _check(SRC)
    assert r.returncode == 0, r.stderr
    files = [p for p in (SRC / "espilon_probe").rglob("*.py") if "__pycache__" not in p.parts]
    assert f"stdlib-only: {len(files)} module(s) of espilon_probe imported from" in r.stdout


def test_a_third_party_import_is_red(tmp_path):
    r = _check(_planted(tmp_path, "_planted.py", "import yaml\n"))
    assert r.returncode == 1
    assert "yaml (from " in r.stderr and "_planted.py" in r.stderr


def test_a_guarded_optional_import_is_red_too(tmp_path):
    # The usual way an optional dependency leaks into a core: it fails over quietly when absent.
    body = "try:\n    import bleak\nexcept ImportError:\n    bleak = None\n"
    r = _check(_planted(tmp_path, "_planted.py", body))
    assert r.returncode == 1
    assert "non-stdlib import attempted: bleak" in r.stderr


def test_a_dynamic_import_is_red(tmp_path):
    body = ("import importlib\ntry:\n    importlib.import_module('pyftdi.spi')\n"
            "except ImportError:\n    pass\n")
    r = _check(_planted(tmp_path, os.path.join("bridges", "_planted.py"), body))
    assert r.returncode == 1                       # pyftdi, the parent, is asked for first
    assert "pyftdi (from " in r.stderr and "_planted.py" in r.stderr


def test_a_lazy_import_inside_a_function_is_the_allowed_pattern(tmp_path):
    body = "def open_adapter():\n    import pyftdi.spi\n    return pyftdi.spi\n"
    r = _check(_planted(tmp_path, "_planted.py", body))
    assert r.returncode == 0, r.stderr


def test_it_refuses_to_start_when_something_was_loaded_before_it():
    r = _check(SRC, "import sys, types", "sys.modules['bleak'] = types.ModuleType('bleak')")
    assert r.returncode == 1
    assert "refused to start, already loaded: bleak" in r.stderr


def test_a_root_without_the_package_is_a_usage_error(tmp_path):
    r = _check(tmp_path)
    assert r.returncode == 2
    assert "no espilon_probe package under" in r.stderr


def test_an_import_through_a_stdlib_helper_is_blamed_on_its_caller(tmp_path):
    # The stdlib exemption covers a stdlib module's own probe, not a stdlib function we call.
    body = ("import pkgutil\ntry:\n    pkgutil.resolve_name('yaml')\n"
            "except ImportError:\n    pass\n")
    r = _check(_planted(tmp_path, "_planted.py", body))
    assert r.returncode == 1
    assert "yaml (from " in r.stderr and "_planted.py via " in r.stderr and "pkgutil.py" in r.stderr
