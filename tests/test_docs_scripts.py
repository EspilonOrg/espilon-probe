"""The site's two scripts and the theme rules they rely on.

docs/assets/brand/recordings.js wraps each terminal recording with a link to the file, a still and a
stop / play button (a reader who asked for reduced motion gets the still first); site.js makes the
empty search panel unfocusable, lets Space switch the theme, and marks a scrolled navigation so its
top edge fades. Both are plain files a browser runs; this test holds what the suite can read:

  - mkdocs.yml loads both, and each file exists and is under docs/ (the image and the sdist carry it);
  - the theme hides an element the script hides: Material's `display` rules on the recording's
    link beat the `hidden` attribute unless the theme says `[hidden] { display: none; }`, which is
    how a reader with reduced motion got the animation AND the button;
  - the focus ring of the theme switch and of the search results is the 2 px blue one;
  - the French banner of an English page spans the text column, not the 46rem of a paragraph;
  - the navigation fades at its top edge only once scrolled.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRAND = ROOT / "docs" / "assets" / "brand"
CSS = (BRAND / "board.css").read_text(encoding="utf-8")


def _rule(selector_re):
    return [body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS) if re.search(selector_re, sel)]


def test_mkdocs_loads_both_scripts():
    conf = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    block = re.search(r"^extra_javascript:\n((?:  - \S+\n)+)", conf, re.M)
    assert block, "no extra_javascript"
    scripts = re.findall(r"  - (\S+)", block.group(1))
    assert scripts == ["assets/brand/recordings.js", "assets/brand/site.js"], scripts
    for s in scripts:
        assert (ROOT / "docs" / s).is_file(), s


def test_what_the_recording_script_hides_stays_hidden():
    js = (BRAND / "recordings.js").read_text(encoding="utf-8")
    assert "link.hidden = true" in js and "still.hidden = false" in js
    assert "prefers-reduced-motion: reduce" in js and "if (reduce) {\n        show(false);" in js
    bodies = _rule(r"\.esp-rec__link\[hidden\]")
    assert bodies and all("display: none;" in b for b in bodies), bodies
    assert _rule(r"\.esp-rec__still\[hidden\]")
    # the rule that used to win over the attribute is still there: the [hidden] rule must follow it
    assert CSS.index(".md-typeset .esp-rec__link { display: inline-block;") < CSS.index(".esp-rec__link[hidden]")


def test_the_theme_switch_and_the_search_results_get_the_blue_ring():
    ring = _rule(r"\.md-option:focus-visible \+ label")
    assert ring and "outline: 2px solid var(--cu);" in ring[0], ring
    assert any("outline: 2px solid var(--cu);" in b for b in _rule(r"\.md-search__scrollwrap:focus-visible"))
    js = (BRAND / "site.js").read_text(encoding="utf-8")
    assert 'ev.key !== " "' in js and "label.click()" in js                 # Space switches
    assert "wrap.tabIndex = list.children.length ? 0 : -1" in js            # no empty panel stop


def test_the_french_banner_spans_the_column():
    bodies = _rule(r"\.md-typeset \.esp-fallback\s*$")
    assert bodies and "max-width: none;" in bodies[0], bodies


def test_the_navigation_fades_only_where_there_is_more():
    bodies = _rule(r"\.md-sidebar__scrollwrap\[data-esp-scrolled\]")
    assert bodies and "mask-image: linear-gradient(to bottom, transparent 0" in bodies[0], bodies
    masked = [sel for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)
              if "mask-image" in body and "scrollwrap" in sel]
    # never unconditionally: the top edge once scrolled, the bottom edge while there is more below
    assert masked and all("[data-esp-scrolled]" in sel or "[data-esp-more]" in sel
                          for sel in masked), masked
    js = (BRAND / "site.js").read_text(encoding="utf-8")
    assert 'wrap.setAttribute("data-esp-scrolled", "")' in js and "wrap.scrollTop > 0" in js
