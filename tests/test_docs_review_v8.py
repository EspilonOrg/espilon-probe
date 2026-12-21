"""The docs-only findings of the eighth documentation review (18/20), each pinned.

- DETAIL 2: on Tested hardware, the Windows run details broke their date at its hyphen on a phone
  ("2026-12-" then "20") and the wheel's file name at one of its hyphens. The date is now written
  out with no-break spaces, the name kept whole (`esp-nw`); measured in Chromium at 320 to 768 px,
  both on one line, and no wider than the page already was at 320.
- Observations: the released sdist differs from the one run on Windows by ten of the eleven files
  of the commit after the run, not by all of them (the development log is not in the sdist); "one
  of those tests fails if one ever is while this page names the current version" read twice; the
  French "les étapes 1 à 7" broke between "1" and "à" at 390 px.

(DETAIL 1 and MINOR 1, the stream ending, belong to the stream lot.) Each test was seen red on
31d1642; the rendered ones need mkdocs (the CI `docs` job, PROBE_REQUIRE_MKDOCS=1).
"""

import importlib.util
import os
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
NBSP = "\u00a0"


def _windows_details() -> str:
    page = (DOCS / "hardware" / "validation.md").read_text(encoding="utf-8")
    section = page[page.index("## serial on Windows"):]
    start = section.index('??? info "Run details and transcript"')
    return section[start:section.index("\n??? ", start + 1)]


def test_the_windows_run_details_write_no_date_that_breaks_at_a_hyphen():
    prose = re.sub(r"`[^`]*`", "", _windows_details())
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", prose), prose
    assert f"run from PowerShell on 21{NBSP}December{NBSP}2026." in prose  # nor between its words


def test_the_windows_wheel_name_is_kept_whole():
    details = _windows_details()
    names = re.findall(r"`(espilon_probe-[^`]+\.whl)`(\{[^}]*\})?", details)
    assert names, "the run details name the wheel"
    for name, attrs in names:
        assert attrs and ".esp-nw" in attrs, f"{name} can break at its hyphens on a phone"


def test_the_windows_run_details_count_the_sdist_difference_right():
    flat = " ".join(_windows_details().split())
    # rc6: the development log is gone from the tree, so every file the commit after the run
    # changes is in the sdist; the page counts them and says the sdist differs by all of them.
    # 1.0.0: eleven, the test that holds the sentence on the run's version moved too.
    assert "updates the test that holds this paragraph: eleven files" in flat
    assert "differs from the one run here by those eleven files" in flat
    # rc8: the notes it moves go to the version the run is of, the one its first line names
    # (a lot that forgets this paragraph leaves it naming the previous pair).
    run = re.search(r"\*\*probe:\*\* (1\.0\.0\S*?),", flat).group(1)
    assert re.search(rf"docstring from 1\.0\.0\S+ to {re.escape(run)}, and updates the test", flat), \
        (run, flat)
    assert "fails if one ever is while" not in flat
    assert ("While this page names the current version, a test (`tests/test_docs_review_v7.py`) "
            "fails as soon as a later commit changes one of those inputs.") in flat


def test_the_french_steps_1_to_7_do_not_break():
    box = (DOCS / "getting-started" / "first-target.fr.md").read_text(encoding="utf-8")
    assert f"les étapes{NBSP}1{NBSP}à{NBSP}7 emploient" in box
    assert "étapes 1 à 7" not in box


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    if os.environ.get("PROBE_REQUIRE_MKDOCS") != "1" and importlib.util.find_spec("mkdocs") is None:
        pytest.skip("mkdocs not installed (pip install -r docs/requirements.txt)")
    out = tmp_path_factory.mktemp("site")
    env = dict(os.environ, NO_MKDOCS_2_WARNING="1")
    r = subprocess.run([sys.executable, "-m", "mkdocs", "build", "--strict", "--site-dir", str(out)],
                       capture_output=True, text=True, timeout=300, cwd=str(ROOT), env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    return out


@pytest.mark.parametrize("lang", ["", "fr/"])
def test_the_rendered_windows_wheel_name_does_not_wrap(site, lang):
    html = (site / lang / "hardware" / "validation" / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<code class="esp-nw">espilon_probe-[^<]+\.whl</code>', html), lang
    assert re.search(f"21(?:{NBSP}|&nbsp;)December(?:{NBSP}|&nbsp;)2026", html), lang


def test_the_rendered_french_steps_keep_their_no_break_spaces(site):
    html = (site / "fr" / "getting-started" / "first-target" / "index.html").read_text(
        encoding="utf-8")
    assert re.search(f"étapes(?:{NBSP}|&nbsp;)1(?:{NBSP}|&nbsp;)à(?:{NBSP}|&nbsp;)7", html)
