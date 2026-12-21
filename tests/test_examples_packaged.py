"""The two example targets ship in the package and run as modules, as the getting-started pages say.

`pip install espilon-probe` is all a reader has: `python -m espilon_probe.examples.toy_target` and
`...can_target` must work from the installed package, with no sdist or checkout. This test refuses:

  - an example that is not a module of the package (setuptools would leave it out of the wheel);
  - a module form that does not start and announce its port;
  - a page, the README or a recording script that still runs an example from a source path
    (`examples/<name>.py`), which only an sdist or a checkout has.
"""

import pathlib
import re
import subprocess
import sys

import pytest

from _host import minimal_env

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "espilon_probe" / "examples"
# Only this checkout's package, and what a child needs to open a socket (on Windows, SYSTEMROOT).
ENV = {**minimal_env(), "PYTHONPATH": str(ROOT / "src")}


def test_the_examples_are_modules_of_the_package():
    assert (PACKAGE / "__init__.py").is_file()
    assert {p.stem for p in PACKAGE.glob("*.py")} >= {"toy_target", "can_target"}
    assert not (ROOT / "examples").exists(), "a second copy of the examples outside the package"


@pytest.mark.parametrize("name", ["toy_target", "can_target"])
def test_the_module_form_starts_and_announces_its_port(name, tmp_path):
    proc = subprocess.Popen([sys.executable, "-m", f"espilon_probe.examples.{name}", "--listen",
                             "127.0.0.1:0"], cwd=tmp_path, env=ENV, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        line = proc.stdout.readline().split()
        assert len(line) == 2 and line[0] == "PROBE_BRIDGE_LISTENING" and line[1].isdigit(), line
    finally:
        proc.kill()
        proc.communicate(timeout=10)


SOURCE_PATH = re.compile(r"(?<![\w.])examples/(toy|can)_target\.py")


def _texts():
    pages = [p for p in (ROOT / "docs").rglob("*.md") if "design" not in p.parts]
    return pages + [ROOT / "README.md"] + sorted((ROOT / "scripts" / "demos").glob("*.demo"))


def test_no_page_runs_an_example_from_a_source_path():
    found = [f"{p.relative_to(ROOT)}: {m.group(0)}" for p in _texts()
             for m in SOURCE_PATH.finditer(p.read_text(encoding="utf-8"))]
    assert not found, found


def test_the_source_path_pattern_sees_one():
    assert SOURCE_PATH.search("$ python examples/toy_target.py")
    assert not SOURCE_PATH.search("python -m espilon_probe.examples.toy_target")
