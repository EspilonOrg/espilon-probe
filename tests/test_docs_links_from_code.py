"""A documentation URL printed by the code points at a page the site really has.

`probe` names a page of https://probe.espilon.net/ in what it prints (the stderr notice of an
experimental backend). The site is built from docs/ by mkdocs with directory URLs, so
`https://probe.espilon.net/<path>/` is `docs/<path>.md` (or `docs/<path>/index.md`), and the page
must be in the nav to be reachable. A renamed or removed page fails here, before a user follows a
dead link.
"""

import pathlib

from espilon_probe import cli

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"


def page_for(url: str) -> pathlib.Path | None:
    """The source page of a site URL, or None when it is not a page of this site."""
    if not url.startswith(cli._DOCS_URL) or not url.endswith("/"):
        return None
    path = url[len(cli._DOCS_URL):].strip("/")
    for candidate in (DOCS / f"{path}.md", DOCS / path / "index.md"):
        if path and candidate.is_file():
            return candidate
    return None


def _in_nav(page: pathlib.Path) -> bool:
    return page.relative_to(DOCS).as_posix() in (ROOT / "mkdocs.yml").read_text(encoding="utf-8")


def test_every_experimental_backend_names_a_real_page():
    experimental = [n for n, (_, st) in cli._BACKENDS.items() if st == "experimental"]
    assert experimental, "no experimental backend left: keep the test meaningful or drop it"
    for name in experimental:
        url = cli._EXPERIMENTAL_DOC.format(backend=name)
        page = page_for(url)
        assert page is not None, f"{url} has no page under docs/"
        assert _in_nav(page), f"{page.relative_to(ROOT)} is not in the nav of mkdocs.yml"


def test_every_real_backend_has_its_page():
    # A backend that turns experimental later must already have the page its notice will name.
    for name in cli._BACKENDS:
        if name == "virtual":
            continue
        page = page_for(cli._EXPERIMENTAL_DOC.format(backend=name))
        assert page is not None and _in_nav(page), name


def test_the_mapping_refuses_what_is_not_a_page():
    assert page_for(cli._DOCS_URL + "hardware/nope/") is None
    assert page_for("https://example.org/hardware/ftdi/") is None
    assert page_for(cli._DOCS_URL + "hardware/ftdi") is None
    assert page_for(cli._DOCS_URL) is None
    assert page_for(cli._DOCS_URL + "hardware/ftdi/") == DOCS / "hardware" / "ftdi.md"
    assert page_for(cli._DOCS_URL + "hardware/") == DOCS / "hardware" / "index.md"
