"""One search index per language: English pages under /, French pages under /fr/.

mkdocs-static-i18n merges every language into ONE search/search_index.json at the root of the
site, so a search on an English page offered the three French pages ("install" found
"Installation" first), and a search on a French page led to the English URLs, out of /fr/ without
saying so. This hook splits that index once every language is built:

  - search/search_index.json keeps the default language's entries only;
  - <locale>/search/search_index.json holds that language's entries, their locations made relative
    to /<locale>/, plus the default language's entries for every page that has no translation, so
    the French search still finds the whole site and leads to the /fr/ copy of each page (which
    says it is in English).

A page that is only in English can carry French search words in its front matter, so that a French
search finds it by the words a French reader types ("débit" for the UART and serial pages):

    search_fr: débit, console série, liaison série

They are added to that page's entry in the French index only (the English index, and the page
itself, are unchanged). A `search_fr` that is not text, on a page that has a translation (its
French text is already searched), or for a page with no entry in the index stops the build.

The French pages read their index from /fr/ because overrides/main.html points the theme's `base`
there on a non-default language. The hook runs at priority -110, after the i18n plugin has built
every language and merged the index (its on_post_build runs at -100), and only once, at the end
of the outer build (the plugin's `building` flag is down again). An entry belongs to a language by
the first segment of its location (`fr/...`); anything else is the default language's. It fails the
build rather than guess: an index it cannot read, an entry without a location, or a language with
no entry at all stops mkdocs.
"""

import html
import json
import pathlib

from mkdocs.exceptions import PluginError
from mkdocs.plugins import event_priority

# {page location in the default language: (source file, its French search words)}, gathered while
# the pages build, used once the merged index exists.
_WORDS: dict[str, tuple[str, str]] = {}


def _i18n(config):
    i18n = config.plugins.get("i18n")
    if i18n is None:
        raise PluginError("i18n_search hook: the i18n plugin is not configured")
    return i18n


def _locales(i18n) -> list[str]:
    return [lang.locale for lang in i18n.config.languages if lang.build]


def search_words(meta: dict, where: str):
    """The French search words of a page's front matter, or None; refuses anything but text."""
    words = meta.get("search_fr")
    if words is None:
        return None
    if not isinstance(words, str) or not words.strip():
        raise PluginError(f"i18n_search hook: {where}: search_fr must be a line of words, "
                          f"not {words!r}")
    return " ".join(words.split())


def split(index: dict, default: str, locales: list[str],
          words: dict[str, tuple[str, str]] | None = None) -> dict[str, dict]:
    """{"" (the default language) or locale: an index} from the merged index. `words` adds French
    search words to the French entry of an untranslated page ({location: (source, words)})."""
    others = [loc for loc in locales if loc != default]
    by_lang = {default: []} | {loc: [] for loc in others}
    for doc in index["docs"]:
        location = doc.get("location")
        if not isinstance(location, str):
            raise PluginError(f"i18n_search hook: an entry has no location: {doc!r}")
        head = location.split("/", 1)[0].split("#", 1)[0]
        if head in others:
            by_lang[head].append(dict(doc, location=location[len(head) + 1:]))
        else:
            by_lang[default].append(doc)

    def page(location: str) -> str:
        return location.split("#", 1)[0]

    words = words or {}
    known = {d["location"] for d in by_lang[default]}
    for location, (source, _) in words.items():
        if location not in known:
            raise PluginError(f"i18n_search hook: {source}: search_fr for a page with no search "
                              f"entry ({location!r})")
    out = {"": dict(index, docs=by_lang[default])}
    for loc in others:
        if not by_lang[loc]:
            raise PluginError(f"i18n_search hook: no search entry for the '{loc}' pages")
        translated = {page(d["location"]) for d in by_lang[loc]}
        for location, (source, _) in words.items():
            if location in translated:
                raise PluginError(f"i18n_search hook: {source}: search_fr on a page that has a "
                                  f"'{loc}' translation")
        fallback = []
        for d in by_lang[default]:
            if page(d["location"]) in translated:
                continue
            if loc == "fr" and d["location"] in words:
                d = dict(d, text=f'{d.get("text", "")} <p>{html.escape(words[d["location"]][1])}</p>')
            fallback.append(d)
        out[loc] = dict(index, docs=by_lang[loc] + fallback)
    return out


def on_pre_build(config) -> None:
    # a new outer build (mkdocs serve rebuilds) starts from no words: none left from the last one
    if getattr(_i18n(config), "building", None) is False:
        _WORDS.clear()


def on_page_markdown(markdown, page, config, files):
    """Gather the French search words of the default language's pages, as they build."""
    i18n = _i18n(config)
    words = search_words(page.meta, page.file.src_uri)
    if words is None:
        return markdown
    locale = getattr(page.file, "locale", None) or i18n.default_language
    if locale == i18n.default_language and not page.url.startswith(
            tuple(f"{loc}/" for loc in _locales(i18n) if loc != i18n.default_language)):
        _WORDS[page.url] = (page.file.src_uri, words)
    return markdown


@event_priority(-110)
def on_post_build(config) -> None:
    i18n = _i18n(config)
    default = i18n.default_language
    # The plugin builds the other languages from inside the first build's on_post_build, with
    # `building` set, and reconfigures the same config object for each; the merged index exists
    # once that outer call has returned and cleared the flag.
    if getattr(i18n, "building", None) is not False:
        return
    site = pathlib.Path(config.site_dir)
    path = site / "search" / "search_index.json"
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(f"i18n_search hook: cannot read {path}: {exc}") from exc
    words = dict(_WORDS)
    _WORDS.clear()
    for key, part in split(index, default, _locales(i18n), words).items():
        target = site / key / "search" / "search_index.json" if key else path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(part, ensure_ascii=False, separators=(",", ":")),
                          encoding="utf-8")
