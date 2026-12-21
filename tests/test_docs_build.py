"""The documentation site builds with `mkdocs build --strict`.

Strict mode turns every warning into a failure: a page missing from the nav or listed there and
absent, a broken relative link or anchor, an absolute link. mkdocs is a build dependency of the
site only (docs/requirements.txt), never of the package, so this test skips when it is not
installed; the CI `docs` job installs it and sets PROBE_REQUIRE_MKDOCS=1, which turns the skip
into a failure.
"""

import importlib.util
import os
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent

if os.environ.get("PROBE_REQUIRE_MKDOCS") != "1" and importlib.util.find_spec("mkdocs") is None:
    pytest.skip("mkdocs not installed (pip install -r docs/requirements.txt)",
                allow_module_level=True)


def test_the_site_builds_strict(tmp_path):
    env = dict(os.environ, NO_MKDOCS_2_WARNING="1")
    r = subprocess.run([sys.executable, "-m", "mkdocs", "build", "--strict", "--site-dir",
                        str(tmp_path / "site")], capture_output=True, text=True, timeout=300,
                       cwd=str(ROOT), env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    for page in ("index.html", "reference/cli/index.html", "hardware/validation/index.html",
                 "404.html"):
        assert (tmp_path / "site" / page).is_file(), page
