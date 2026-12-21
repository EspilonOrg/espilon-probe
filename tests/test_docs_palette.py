"""The colours of the docs theme that carry meaning stay legible, in both palettes.

docs/assets/brand/board.css defines one block of custom properties per Material scheme (slate,
the dark "Board", and default, the light "Datasheet"). This test reads both blocks and refuses:

  - a section label colour (--cu, the Espilon blue of the left navigation and the drawer) under
    4.5:1 against the page (WCAG AA for text);
  - a search field whose edge (--field-line) is under 3:1 against the header or against its own
    fill (WCAG 1.4.11: a field must read as a field);
  - a sheet where the section labels or the drawer title are not drawn in --cu, or where the left
    column does not start at 60em (the laptop width that used to get only the drawer).

A property this parser cannot read (not a 3- or 6-digit hex) fails rather than be skipped.
"""

import pathlib
import re

import pytest

CSS = pathlib.Path(__file__).resolve().parent.parent / "docs" / "assets" / "brand" / "board.css"


def scheme(css, name):
    """{property: value} of the `[data-md-color-scheme="<name>"] { ... }` block."""
    m = re.search(r'\[data-md-color-scheme="%s"\]\s*\{([^}]*)\}' % re.escape(name), css)
    assert m, f"no block for the {name} scheme"
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))


def rgb(value):
    value = value.strip()
    m = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", value)
    if not m:
        raise AssertionError(f"not a hex colour this test can read: {value!r}")
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def luminance(color):
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("a,b,expect", [
    ("#000000", "#ffffff", 21.0),
    ("#fff", "#ffffff", 1.0),
    ("#0070c0", "#f4f3ef", 4.64),
])
def test_the_contrast_formula(a, b, expect):
    assert round(contrast(a, b), 2) == expect


@pytest.mark.parametrize("value", ["rgba(0, 0, 0, .5)", "var(--x)", "#12345"])
def test_a_colour_this_test_cannot_read_fails(value):
    with pytest.raises(AssertionError):
        rgb(value)


@pytest.mark.parametrize("name,blue", [("slate", "#0099ff"), ("default", "#0070c0")])
def test_the_section_labels_are_espilon_blue_and_legible(name, blue):
    props = scheme(CSS.read_text(encoding="utf-8"), name)
    assert props["--cu"].strip().lower() == blue
    assert contrast(props["--cu"], props["--board"]) >= 4.5


@pytest.mark.parametrize("name", ["slate", "default"])
def test_the_search_field_reads_as_a_field(name):
    props = scheme(CSS.read_text(encoding="utf-8"), name)
    assert contrast(props["--field-line"], props["--board"]) >= 3
    assert contrast(props["--field-line"], props["--field"]) >= 3
    assert contrast(props["--silk-dim"], props["--field"]) >= 4.5      # the placeholder


def test_a_weak_palette_is_refused():
    css = CSS.read_text(encoding="utf-8").replace("--field-line: #6a6a78;", "--field-line: #2c2c34;")
    props = scheme(css, "slate")
    assert contrast(props["--field-line"], props["--board"]) < 3


def _rules(css, selector_part):
    """The declarations of every rule whose selector contains `selector_part`."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css) if selector_part in sel]


def test_the_section_labels_and_the_drawer_title_use_the_blue():
    css = CSS.read_text(encoding="utf-8")
    for part in (".md-nav__item--section > .md-nav__link",
                 '.md-nav--primary .md-nav__title[for="__drawer"]',
                 ".md-nav__item--section > .md-nav__container > .md-nav__link"):
        bodies = _rules(css, part)
        assert bodies, part
        assert any(re.search(r"(?<![\w-])color:\s*var\(--cu\)", b) for b in bodies), part


def test_the_left_column_starts_at_960_px():
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)
    # every block for the range (the header has its own, for its spacing there)
    starts = [m.end() for m in re.finditer(
        r"@media screen and \(min-width: 60em\) and \(max-width: 76\.234375em\) \{", css)]
    assert starts, "no block for the 60em to 76.25em range"
    block = "\n".join(css[at:css.index("\n}\n", at)] for at in starts)
    assert re.search(r'\.md-header__button\[for="__drawer"\],\s*\.md-overlay \{ display: none; \}',
                     block), "the drawer button is still shown from 60em"
    assert re.search(r"\.md-sidebar--primary,[^{]*\{[^}]*position: sticky;[^}]*transform: none;",
                     block), "the navigation is still a drawer from 60em"


@pytest.mark.parametrize("name", ["slate", "default"])
def test_blue_text_is_legible_on_every_surface_it_sits_on(name):
    # Links, admonition titles, terms and commands are --cu-text: on the page, on the tinted panels
    # (admonitions, code blocks, table headers) and on the inline code chip. Measured before: the
    # light links on the panels were #0070c0 on #ebe9e3, 4.24:1.
    props = scheme(CSS.read_text(encoding="utf-8"), name)
    for surface in ("--board", "--mask-2", "--chip"):
        assert contrast(props["--cu-text"], props[surface]) >= 4.5, surface


@pytest.mark.parametrize("name", ["slate", "default"])
def test_inline_code_reads_on_its_chip(name):
    props = scheme(CSS.read_text(encoding="utf-8"), name)
    assert contrast(props["--md-typeset-color"], props["--chip"]) >= 4.5
    assert contrast(props["--silk-dim"], props["--mask-2"]) >= 4.5       # prompt, output, comments


def test_the_light_links_of_before_are_refused_on_a_panel():
    assert contrast("#0070c0", "#ebe9e3") < 4.5


def test_blue_text_uses_the_text_blue():
    css = CSS.read_text(encoding="utf-8")
    for part in (".md-typeset a {", ".esp-cmd,", "code.esp-term"):
        bodies = _rules(css, part.rstrip(" {,"))
        assert any("var(--cu-text)" in b for b in bodies), part
