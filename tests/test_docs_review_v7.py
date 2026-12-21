"""The findings of the seventh documentation review (19/20), each pinned.

- DETAIL 1: the "On an Espilon lab instead" box of Your first target promised "the same verbs" to
  a lab that answers two of them, did not say where to go next, and put a 41-line transcript before
  step 1 for every reader; its date broke at its hyphen on a phone.
- DETAIL 2: the README's block to type left out the command that gives CODE, and the board's
  answers skipped the same step.
- DETAIL 3: the Windows proof page (its own test, tests/test_docs_claims.py).
- DETAIL 4: the UART page did not say the connection-closed case and its exit status 1, and the
  exit-code table filed every timeout under 1, while a read that times out exits 0.
- Observations: `uart write` read as "written on the line"; `--expect` and a cut; the bar of the
  active navigation link turning grey under keyboard focus; "the unit sets no PrivateTmp=" while it
  wrote PrivateTmp=no; the refusal from probe opening on 90 characters of which-process preamble.

Each test was seen red on 12dbe58.
"""

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"


def _box(page, title):
    text = (DOCS / "getting-started" / page).read_text(encoding="utf-8")
    start = text.index(f'!!! lab "{title}"')
    return text[start:text.index("\n## 1. ", start)]


@pytest.mark.parametrize("page, title, says", [
    ("first-target.md", "On an Espilon lab instead",
     ("is a UART board", "`scan` and `uart`", "[UART page](../protocols/uart.md)",
      "steps 1 to 7 use the example")),
    ("first-target.fr.md", "Sur un lab Espilon plutôt",
     ("est une carte UART", "`scan`\n    et `uart`", "[page UART](../protocols/uart.md)",
      "les étapes\u00a01\u00a0à\u00a07 emploient")),
])
def test_the_lab_box_says_what_the_lab_answers_and_where_its_verbs_are(page, title, says):
    box = _box(page, title)
    for words in says:
        assert words in box, (page, words)
    assert "same verbs" not in box and "mêmes verbes" not in box, page
    assert "$ probe uart send status" in box


@pytest.mark.parametrize("page, title", [("first-target.md", "On an Espilon lab instead"),
                                         ("first-target.fr.md", "Sur un lab Espilon plutôt")])
def test_the_lab_transcript_is_folded_and_the_box_is_short(page, title):
    box = _box(page, title)
    fold = box.index('    ??? example "')
    assert fold < box.index("```{.console .no-copy .esp-notab}"), "the transcript is not folded"
    assert box[:fold].count("\n") <= 16, box[:fold]       # what every reader sees, before the fold
    # No date with hyphens in the prose of the box (it broke at a hyphen on a phone).
    prose = re.sub(r"```.*?```", "", box, flags=re.S)
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", prose), prose


def test_the_readme_types_the_command_that_gives_the_code_and_shows_its_answer():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    block = re.search(r"```sh\n(export ESP_PROBE=tcp://espilon\.net:PORT\n.*?)```", readme,
                      re.S).group(1)
    assert block.splitlines() == ["export ESP_PROBE=tcp://espilon.net:PORT",
                                  'probe uart send "led on"', "probe uart send status",
                                  'probe uart send "claim CODE"'], block
    answers = readme[readme.index("<pre>\nwelcome&gt; led on"):]
    answers = answers[:answers.index("</pre>")]
    assert answers.index("welcome&gt; status") < answers.index("pairing   5FA1-8FDF") \
        < answers.index("welcome&gt; claim 5FA1-8FDF"), answers


def test_the_uart_page_says_the_cut_and_its_exit_status():
    uart = (DOCS / "protocols" / "uart.md").read_text(encoding="utf-8")
    read = uart[uart.index("## Read and write"):uart.index("## Send a command")]
    flat = " ".join(read.split())                       # the wrap of the paragraph is free
    assert "`probe: the connection closed after N.Ns, before the read was over: ...`" in flat
    assert "and the exit status is 1" in flat
    trouble = uart[uart.index("## Troubleshooting"):]
    assert "**`probe: the connection closed after N.Ns, before the read was over`.**" in trouble
    assert "once the\n  bridge has taken them" in read          # uart write: not "on the line"
    assert "`--expect` judges what came during the read" in uart


def test_the_exit_codes_say_a_read_that_times_out_exits_0():
    env = (DOCS / "reference" / "environment.md").read_text(encoding="utf-8")
    table = env[env.index("## Exit status"):env.index("## Environment variables")]
    assert "a connection or handshake timeout" in table and "a connection cut during a read" in table
    assert "A read that times out is not a failure" in table
    assert "refusing, timeout, unreadable" not in table


def test_the_active_navigation_link_keeps_its_blue_bar_under_keyboard_focus():
    css = (DOCS / "assets" / "brand" / "board.css").read_text(encoding="utf-8")
    rule = re.search(r"(\.md-sidebar--primary \.md-nav__link--active,[^{]*)\{([^}]*)\}", css)
    selectors, body = rule.group(1), rule.group(2)
    assert ".md-sidebar--primary .md-nav__link--active:focus-visible" in selectors
    assert "border-left-color: var(--cu);" in body
    # Later in the sheet than the focus rule of every link, at the same specificity: it wins.
    assert css.index(".md-nav__link--active:focus-visible") > css.index(
        ".md-sidebar--primary .md-nav__link:focus-visible")


def test_the_service_page_says_what_the_unit_sets():
    page = (DOCS / "server" / "probe-bridge.md").read_text(encoding="utf-8")
    assert "sets no `PrivateTmp=`" not in page
    assert "The unit sets `PrivateTmp=yes`" in page and "/run/probe-bridge" in page


# --- DETAIL 3: the Windows proof names what it ran, and the released wheel is that one ----------

VALIDATION = DOCS / "hardware" / "validation.md"
TRANSCRIPT_WIN = DOCS / "hardware" / "validation" / "windows" / "windows-vm-com1.txt"


def _windows_run():
    """(version, commit, wheel sha256) as the Windows section of Tested hardware states them."""
    page = VALIDATION.read_text(encoding="utf-8")
    section = page[page.index("## serial on Windows"):]
    m = re.search(r"\*\*probe:\*\* (1\.0\.0\S*?), the wheel and the sdist built from commit "
                  r"`([0-9a-f]{7,40})`", section)
    # The wheel name may carry an attribute list (`{ .esp-nw }`: kept whole on a phone).
    sha = re.search(r"`espilon_probe-[^`]+-py3-none-any\.whl`(?:\{[^}]*\})?, sha256\s+"
                    r"`([0-9a-f]{64})`", section)
    assert m and sha, "the Windows run details must name the version, the commit and the sha256"
    return m.group(1), m.group(2), sha.group(1)


def test_the_windows_transcript_prints_the_hashes_it_checked():
    version, commit, sha = _windows_run()
    text = TRANSCRIPT_WIN.read_text(encoding="utf-8")
    assert f"built from commit {commit} " in text
    assert "Get-FileHash -Algorithm SHA256" in text
    assert text.count(f"{sha}  espilon_probe-{version}-py3-none-any.whl") == 2, \
        "SHA256SUMS and Get-FileHash, both in the published transcript"


def test_the_wheel_of_the_current_version_is_the_one_the_windows_run_tested():
    """While the page names the current version, no wheel input may have changed since the commit
    the Windows run built from: then the release build (SOURCE_DATE_EPOCH from the last change of a
    wheel input) gives that same wheel, byte for byte. A change of a wheel input after the run
    means: run Windows again, or say on the page what the run did not cover."""
    import importlib.util
    import shutil
    import subprocess

    from espilon_probe import __version__
    version, commit, _ = _windows_run()
    if version != __version__:
        pytest.skip(f"the Windows run is of {version}, the code is {__version__}")
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("needs the git history (not an sdist)")
    known = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{commit}^{{commit}}"],
                           capture_output=True)
    if known.returncode != 0:
        pytest.skip(f"commit {commit} is not in this clone (a shallow one)")
    spec = importlib.util.spec_from_file_location("sde", ROOT / "scripts" / "source_date_epoch.py")
    sde = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sde)
    assert subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", commit, "HEAD"],
                          capture_output=True).returncode == 0, f"{commit} is not an ancestor"
    changed = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", commit, "--",
                              *sde.WHEEL_INPUTS], capture_output=True, text=True, check=True)
    assert changed.stdout == "", (f"wheel inputs changed since the Windows run ({commit}):\n"
                                  + changed.stdout)
