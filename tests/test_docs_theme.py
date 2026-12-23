"""The Espilon header, drawer and footer of the documentation site reach every page, from every build.

The site's templates live in contrib/docs-site/overrides/ (mkdocs.yml, theme.custom_dir). Three
builds read them: the CI `docs` job from the checkout, the image from contrib/docs-site/Dockerfile,
and the test suite inside an unpacked sdist. A templates directory one of them does not carry
breaks that build (mkdocs refuses a missing custom_dir), and a template that stops rendering the
header leaves a site with no way back to the other Espilon sites. This test checks:

  - the custom_dir named in mkdocs.yml exists, is under contrib/ (which MANIFEST.in grafts into
    the sdist), and is copied by the Dockerfile before the build step;
  - on a real build (skipped without mkdocs, like test_docs_build.py, and a failure in the CI job
    where PROBE_REQUIRE_MKDOCS=1), every page of both languages has the header with its links,
    the EN / FR switch marking the page's own language, the palette switch, the footer with the
    association and the licence, and no repository widget (it calls the GitHub API on every view);
  - the build hook in contrib/docs-site/hooks/ is shipped the same way, and leaves one 404 page
    per language (English at the root, French in fr/, each switching to the languages' homes),
    failing the build rather than guessing; nginx serves each its 404 and one site map;
  - the French nav names its sections in French;
  - each language searches its own index (hooks/i18n_search.py), a French copy of an English page
    says so, is marked lang="en" and is canonical to the English page;
  - every page has its own description, Open Graph and Twitter tags, absolute alternates and no
    generator meta; the footer names the version hooks/probe_version.py read, and that hook stops
    the build on a source it cannot read.
"""

import importlib.util
import os
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
LINKS = ("https://learn.espilon.net", "https://github.com/EspilonOrg/espilon-probe",
         "https://espilon.net")


def _custom_dir() -> str:
    conf = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    m = re.search(r"^\s+custom_dir:\s*(\S+)\s*$", conf, re.M)
    assert m, "mkdocs.yml: theme.custom_dir is not set"
    return m.group(1)


def _hooks() -> list[str]:
    conf = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    block = re.search(r"^hooks:\n((?:  - \S+\n)+)", conf, re.M)
    assert block, "mkdocs.yml: no hooks (contrib/docs-site/hooks/i18n_404.py)"
    return re.findall(r"  - (\S+)", block.group(1))


@pytest.mark.parametrize("kind", ["custom_dir", "hooks"])
def test_the_templates_and_hooks_ship_with_every_build(kind):
    paths = [_custom_dir()] if kind == "custom_dir" else _hooks()
    assert "graft contrib" in (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    docker = (ROOT / "contrib" / "docs-site" / "Dockerfile").read_text(encoding="utf-8")
    build = re.search(r"^RUN .*\bmkdocs build\b", docker, re.M)
    assert build, "the Dockerfile has no mkdocs build step"
    for path in paths:
        assert (ROOT / path).exists(), path
        assert path.startswith("contrib/"), f"{path}: not grafted into the sdist (MANIFEST.in)"
        # the Dockerfile copies the path itself or the directory holding it
        copies = [m for m in re.finditer(r"^COPY (\S+) (\S+)$", docker, re.M)
                  if path.rstrip("/") + "/" == m.group(1) or
                  (m.group(1).endswith("/") and path.startswith(m.group(1)))]
        assert copies, f"the Dockerfile does not copy {path}"
        assert copies[0].start() < build.start(), f"{path}: copied after the build step"
    if kind == "custom_dir":
        assert (ROOT / paths[0] / "partials" / "header.html").is_file(), paths[0]


def _pages(site: pathlib.Path):
    return sorted(p for p in site.rglob("index.html") if p.is_file())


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


def check_page(html: str, where: str) -> None:
    """Raise AssertionError when a built page lacks a part of the Espilon header or footer."""
    header = html[html.index('class="md-header'):html.index("</header>")]
    assert 'class="esp-brand"' in header and ">probe<" in header, where
    for link in LINKS:
        assert f'href="{link}"' in header, (where, link)
    assert 'data-md-component="palette"' in header, where
    lang = "fr" if where.startswith("fr/") else "en"
    current = re.findall(r'hreflang="(\w+)"[^>]*esp-lang__link--current', header)
    assert current == [lang], (where, current)
    assert "md-source" not in html and "md-header__source" not in html, where
    footer = html[html.index('class="md-footer esp-footer"'):]
    assert "loi 1901" in footer and "GPL-3.0-or-later" in footer, where


def test_every_page_has_the_espilon_header_and_footer(site):
    pages = _pages(site)
    assert len(pages) > 40, len(pages)
    for page in pages:
        check_page(page.read_text(encoding="utf-8"), page.relative_to(site).as_posix())


@pytest.mark.parametrize("old, new", [
    ('href="https://learn.espilon.net"', 'href="#"'),                       # a link gone
    ('esp-lang__link esp-lang__link--current', 'esp-lang__link'),            # no current language
    ('data-md-component="palette"', 'data-md-component="x"'),                # no palette switch
    ('</header>', '<div class="md-header__source"></div></header>'),         # the GitHub widget back
    ('loi 1901', 'loi'),                                                     # no association
])
def test_the_check_sees_a_broken_page(site, old, new):
    html = (site / "index.html").read_text(encoding="utf-8")
    assert old in html
    check_page(html, "index.html")
    with pytest.raises(AssertionError):
        check_page(html.replace(old, new), "index.html")


def test_the_check_sees_the_wrong_language(site):
    html = (site / "fr" / "index.html").read_text(encoding="utf-8")
    check_page(html, "fr/index.html")
    with pytest.raises(AssertionError):           # the English page checked as the French one
        check_page(html, "index.html")


def _html_lang(html: str) -> str:
    m = re.search(r'<html lang="(\w+)"', html)
    assert m, "no <html lang>"
    return m.group(1)


def test_each_language_has_its_own_404_page(site):
    root, fr = site / "404.html", site / "fr" / "404.html"
    assert _html_lang(root.read_text(encoding="utf-8")) == "en"
    assert _html_lang(fr.read_text(encoding="utf-8")) == "fr"
    for page, lang in ((root, "en"), (fr, "fr")):
        header = page.read_text(encoding="utf-8")
        header = header[header.index('class="md-header'):header.index("</header>")]
        # no page of its own: the switch goes to each language's home, marking its own language
        links = dict(re.findall(r'href="([^"]+)" hreflang="(\w+)"', header))
        assert sorted(links.values()) == ["en", "fr"], (page, links)
        assert {v: k for k, v in links.items()} == {"en": "/", "fr": "/fr/"}, (page, links)
        current = re.findall(r'hreflang="(\w+)"[^>]*esp-lang__link--current', header)
        assert current == [lang], (page, current)


def test_the_nginx_config_serves_each_language_its_404_and_one_site_map():
    conf = (ROOT / "contrib" / "docs-site" / "nginx.conf").read_text(encoding="utf-8")
    fr = conf[conf.index("location /fr/ {"):]
    fr = fr[:fr.index("}")]
    assert "error_page 404 /fr/404.html;" in fr
    assert "\n    error_page 404 /404.html;" in conf
    sitemap = conf[conf.index("location ~ ^(?<page_dir>/.+/)sitemap\\.xml$ {"):]
    assert "index.html) {\n            return 404;" in sitemap      # only below a real page
    assert "try_files /sitemap.xml =404;" in sitemap


def test_the_french_nav_names_its_sections_in_french(site):
    html = (site / "fr" / "index.html").read_text(encoding="utf-8")
    nav = html[html.index('class="md-nav md-nav--primary"'):html.index("md-sidebar--secondary")]
    for name in ("Démarrer", "Protocoles", "Matériel réel", "Matériel testé", "Servir un appareil",
                 "Écrire une cible", "Référence", "Verbes communs", "Feuille de route",
                 "Journal des versions"):
        assert name in nav, name
    for name in ("Getting started", "Real hardware", "Tested hardware", "Serve a device",
                 "Write a target", "Reference<", "Core verbs", "Roadmap", "Changelog"):
        assert name not in nav, name


class _Plugin:
    default_language = "en"


class _Config:
    def __init__(self, site_dir, language):
        self.site_dir = str(site_dir)
        self.theme = {"language": language}
        self.plugins = {"i18n": _Plugin()}


def _require_mkdocs():
    # The hooks import mkdocs: skipped without it like the site build above, and never skipped in
    # the CI `docs` job (PROBE_REQUIRE_MKDOCS=1), which installs it.
    if os.environ.get("PROBE_REQUIRE_MKDOCS") != "1" and importlib.util.find_spec("mkdocs") is None:
        pytest.skip("mkdocs not installed (pip install -r docs/requirements.txt)")


def _plugin_error():
    _require_mkdocs()
    from mkdocs.exceptions import PluginError
    return PluginError


def _hook():
    _require_mkdocs()
    import importlib.util as iu
    spec = iu.spec_from_file_location("i18n_404", ROOT / "contrib/docs-site/hooks/i18n_404.py")
    module = iu.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_404_hook_keeps_the_default_page_at_the_root(tmp_path):
    hook = _hook()
    hook.on_pre_build(_Config(tmp_path, "en"))
    (tmp_path / "404.html").write_text("en")
    hook.on_post_build(_Config(tmp_path, "en"))
    (tmp_path / "404.html").write_text("fr")                 # the French build overwrites it
    hook.on_post_build(_Config(tmp_path, "fr"))
    assert (tmp_path / "404.html").read_text() == "en"
    assert (tmp_path / "fr" / "404.html").read_text() == "fr"


def test_the_404_hook_fails_rather_than_guess(tmp_path):
    hook = _hook()
    PluginError = _plugin_error()
    (tmp_path / "404.html").write_text("fr")
    with pytest.raises(PluginError):                         # a language before the default one
        hook.on_post_build(_Config(tmp_path, "fr"))
    (tmp_path / "404.html").unlink()
    with pytest.raises(PluginError):                         # no 404 page written
        hook.on_post_build(_Config(tmp_path, "en"))
    config = _Config(tmp_path, "en")
    config.plugins = {}
    with pytest.raises(PluginError):                         # no i18n plugin to ask
        hook.on_pre_build(config)


# ---- the search index per language, the page meta, the version -----------------------------------

def _load_hook(name):
    _require_mkdocs()
    import importlib.util as iu
    spec = iu.spec_from_file_location(name, ROOT / "contrib" / "docs-site" / "hooks" / f"{name}.py")
    module = iu.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_image_copies_the_version_source_before_its_build():
    source = _load_hook("probe_version").SOURCE.as_posix()
    docker = (ROOT / "contrib" / "docs-site" / "Dockerfile").read_text(encoding="utf-8")
    copy = f"COPY {source} {source}"
    build = re.search(r"^RUN .*\bmkdocs build\b", docker, re.M)
    assert copy in docker and docker.index(copy) < build.start()


def test_the_version_hook_reads_one_line_or_stops(tmp_path):
    PluginError = _plugin_error()
    hook = _load_hook("probe_version")
    assert hook.read_version(ROOT / hook.SOURCE) == re.search(
        r'^__version__ = "([^"]+)"', (ROOT / hook.SOURCE).read_text(encoding="utf-8"), re.M).group(1)
    for text in ("", '__version__ = "1.0"\n__version__ = "1.1"\n', "version = 1\n"):
        bad = tmp_path / "init.py"
        bad.write_text(text, encoding="utf-8")
        with pytest.raises(PluginError):
            hook.read_version(bad)
    with pytest.raises(PluginError):
        hook.read_version(tmp_path / "absent.py")


def test_the_search_split_keeps_each_language_apart():
    hook = _load_hook("i18n_search")
    index = {"config": {"lang": ["en", "fr"]}, "docs": [
        {"location": "", "title": "Home"},
        {"location": "concepts/", "title": "Concepts"},
        {"location": "getting-started/install/#with-pip", "title": "With pip"},
        {"location": "getting-started/install/", "title": "Install"},
        {"location": "fr/", "title": "Accueil"},
        {"location": "fr/getting-started/install/", "title": "Installation"},
    ]}
    out = hook.split(index, "en", ["en", "fr"])
    assert [d["title"] for d in out[""]["docs"]] == ["Home", "Concepts", "With pip", "Install"]
    # French: its own pages, then the English pages it has no translation of, under /fr/
    assert [(d["location"], d["title"]) for d in out["fr"]["docs"]] == [
        ("", "Accueil"), ("getting-started/install/", "Installation"), ("concepts/", "Concepts")]
    assert out["fr"]["config"] == index["config"]


def test_the_search_split_fails_rather_than_guess():
    PluginError = _plugin_error()
    hook = _load_hook("i18n_search")
    with pytest.raises(PluginError):                         # an entry without a location
        hook.split({"docs": [{"title": "x"}]}, "en", ["en", "fr"])
    with pytest.raises(PluginError):                         # a language with no entry at all
        hook.split({"docs": [{"location": "", "title": "Home"}]}, "en", ["en", "fr"])


def test_french_search_words_go_to_the_french_entry_of_an_english_page_only():
    hook = _load_hook("i18n_search")
    index = {"docs": [
        {"location": "", "title": "Home", "text": "<p>home</p>"},
        {"location": "protocols/uart/", "title": "UART", "text": "<p>serial</p>"},
        {"location": "protocols/uart/#verbs", "title": "Verbs", "text": "<p>read</p>"},
        {"location": "fr/", "title": "Accueil", "text": "<p>accueil</p>"},
    ]}
    words = {"protocols/uart/": ("protocols/uart.md", "débit, console série")}
    out = hook.split(index, "en", ["en", "fr"], words)
    fr = {d["location"]: d["text"] for d in out["fr"]["docs"]}
    assert fr["protocols/uart/"] == "<p>serial</p> <p>débit, console série</p>"
    assert fr["protocols/uart/#verbs"] == "<p>read</p>"                 # the page entry only
    assert "débit" not in str(out[""]["docs"])                          # English: unchanged
    assert index["docs"][1]["text"] == "<p>serial</p>"                  # the merged index too
    assert hook.search_words({"search_fr": "  débit,\n bauds "}, "x.md") == "débit, bauds"
    assert hook.search_words({}, "x.md") is None


@pytest.mark.parametrize("words,meta", [
    ({"absent/": ("absent.md", "débit")}, None),                       # a page with no entry
    ({"": ("index.md", "accueil")}, None),                              # a page that is translated
    (None, {"search_fr": ["débit"]}),                                   # not a line of words
    (None, {"search_fr": "  "}),
])
def test_french_search_words_fail_rather_than_guess(words, meta):
    PluginError = _plugin_error()
    hook = _load_hook("i18n_search")
    index = {"docs": [{"location": "", "title": "Home"}, {"location": "fr/", "title": "Accueil"}]}
    with pytest.raises(PluginError):
        if meta is not None:
            hook.search_words(meta, "x.md")
        else:
            hook.split(index, "en", ["en", "fr"], words)


def _index(path):
    import json
    return json.loads(path.read_text(encoding="utf-8"))["docs"]


def test_a_french_search_finds_an_english_page_by_its_french_words(site):
    en, fr = _index(site / "search" / "search_index.json"), _index(site / "fr" / "search" / "search_index.json")
    found = sorted(d["location"] for d in fr if "débit" in d["text"])
    # the two English pages by their search_fr words; the French Install page (Dépannage: "vérifiez
    # le débit") and the French shell page (the `baud` command) by their own prose
    assert found == ["getting-started/install/#depannage", "getting-started/shell/#a-uart-lab",
                     "getting-started/shell/#from-the-shell-to-the-command-line",
                     "hardware/serial/", "protocols/uart/"], found
    assert not [d for d in en if "débit" in d.get("text", "")]
    # every English-only page of the nav carries French words, the generated CLI reference aside
    pages = [p for p in (ROOT / "docs").rglob("*.md")
             if not p.name.endswith(".fr.md") and not p.with_suffix(".fr.md").exists()
             and "design" not in p.parts and p.parent.name != "cli"]
    missing = [p.relative_to(ROOT).as_posix() for p in pages
               if "\nsearch_fr: " not in p.read_text(encoding="utf-8").split("\n---\n", 1)[0]]
    assert not missing, missing


def test_lines_of_a_code_block_stay_apart_in_the_search_index(site):
    text = " ".join(d.get("text", "") for d in _index(site / "search" / "search_index.json"))
    assert "infobackend" not in text and "$ probe info\nbackend: virtual" in text


def test_each_language_searches_its_own_index(site):
    en, fr = _index(site / "search" / "search_index.json"), _index(site / "fr" / "search" / "search_index.json")
    assert not [d for d in en if d["location"].startswith("fr/")]
    assert not [d for d in fr if d["location"].startswith("fr/")]     # relative to /fr/
    titles = {d["location"]: d["title"] for d in fr}
    assert titles["getting-started/install/"] == "Installation"
    assert "concepts/" in titles                                      # an English-only page, kept
    html = (site / "fr" / "concepts" / "index.html").read_text(encoding="utf-8")
    assert '+ "/fr/";' in html                                        # the French base
    assert '+ "/fr/";' not in (site / "concepts" / "index.html").read_text(encoding="utf-8")


def _head(page):
    html = page.read_text(encoding="utf-8")
    return html[:html.index("</head>")]


def _articles(html):
    return re.findall(r"<article\b[^>]*>", html)


def test_a_french_copy_of_an_english_page_says_so(site):
    html = (site / "fr" / "concepts" / "index.html").read_text(encoding="utf-8")
    assert "Cette page n'est disponible qu'en anglais" in html
    # The language is on the <article> that holds the English text, the one a screen reader reads
    # (a wrapper inside it was not enough); the banner inside it stays French.
    assert _articles(html) == ['<article class="md-content__inner md-typeset" lang="en">'], _articles(html)
    article = html[html.index("<article"):html.index("</article>")]
    assert '<p class="esp-fallback" lang="fr">' in article
    assert '<h1 id="concepts">' in article                            # the page's text, inside it
    head = _head(site / "fr" / "concepts" / "index.html")
    assert '<link rel="canonical" href="https://probe.espilon.net/concepts/">' in head
    assert 'hreflang="fr"' not in head                                # not a French alternate
    translated = (site / "fr" / "getting-started" / "install" / "index.html").read_text(encoding="utf-8")
    assert "Cette page n'est disponible qu'en anglais" not in translated
    assert _articles(translated) == ['<article class="md-content__inner md-typeset">']


def test_every_french_copy_of_an_english_page_marks_its_article_english(site):
    translated = {"", "getting-started/install/", "getting-started/first-target/",
                  "getting-started/shell/"}
    seen = 0
    for page in _pages(site / "fr"):
        where = page.parent.relative_to(site / "fr").as_posix() + "/"
        where = "" if where == "./" else where
        html = page.read_text(encoding="utf-8")
        if where.startswith("search/") or 'class="md-content__inner' not in html:
            continue
        if where in translated:
            assert ' lang="en"' not in "".join(_articles(html)), where
        else:
            assert _articles(html) == ['<article class="md-content__inner md-typeset" lang="en">'], where
            seen += 1
    assert seen >= 30, seen


def test_every_page_has_its_meta(site):
    seen = set()
    for page in _pages(site):
        head = _head(page)
        where = page.relative_to(site).as_posix()
        assert '<meta name="generator"' not in head, where
        desc = re.search(r'<meta name="description" content="([^"]*)"', head)
        assert desc and desc.group(1), where
        if not where.startswith("fr/"):
            seen.add(desc.group(1))
        for tag in ('property="og:title"', 'property="og:image" content="https://probe.espilon.net/assets/brand/social.png"',
                    'name="twitter:card" content="summary_large_image"', 'rel="canonical" href="https://probe.espilon.net/'):
            assert tag in head, (where, tag)
        for href in re.findall(r'<link rel="alternate" href="([^"]+)" hreflang=', head):
            assert href.startswith("https://probe.espilon.net/"), (where, href)
    english = [p for p in _pages(site) if not p.relative_to(site).as_posix().startswith("fr/")]
    assert len(seen) == len(english), "two English pages share a description"
    assert "<title>CLI reference - espilon-probe</title>" in _head(site / "reference" / "cli" / "index.html")
    assert (site / "robots.txt").read_text(encoding="utf-8").startswith("User-agent: *")


def test_the_footer_names_the_version(site):
    version = _load_hook("probe_version").read_version(ROOT / "src" / "espilon_probe" / "__init__.py")
    assert f"Documentation for probe {version}" in (site / "index.html").read_text(encoding="utf-8")
    assert f"Documentation de probe {version}" in (site / "fr" / "index.html").read_text(encoding="utf-8")


def test_no_page_loads_anything_from_another_server(site):
    """Fonts, scripts and sheets come from the site itself: no visitor address leaves for a font
    server (the theme's Google Fonts link is off, IBM Plex is served from assets/fonts/)."""
    remote = re.compile(r'<(?:link|script|img)\b[^>]*\b(?:href|src)="(https?:)?//(?!probe\.espilon\.net/)'
                        r'[^"]*"', re.I)
    for page in _pages(site):
        text = page.read_text(encoding="utf-8")
        where = page.relative_to(site).as_posix()
        assert "fonts.googleapis.com" not in text and "fonts.gstatic.com" not in text, where
        found = [m.group(0) for m in remote.finditer(text) if "rel=\"alternate\"" not in m.group(0)
                 and "rel=\"canonical\"" not in m.group(0)]
        assert not found, (where, found[:3])
    css = (site / "assets" / "fonts" / "plex.css").read_text(encoding="utf-8")
    for url in re.findall(r'url\("([^"]+)"\)', css):
        assert (site / "assets" / "fonts" / url).is_file(), url
