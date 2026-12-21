"""Each language keeps its own 404 page: the English one at the root, the French one in fr/.

mkdocs-static-i18n builds the default language into the site directory, then each other language
into the SAME directory with its pages under <locale>/. mkdocs writes its static templates (404.html)
at the root of the site directory on every one of those builds, so the last language built wins:
the site's root 404.html was French. nginx serves /404.html for a missing page and /fr/404.html
for a missing page under /fr/ (contrib/docs-site/nginx.conf).

This hook runs after each language's build, before the i18n plugin starts the next one (hooks
run at priority 0, the plugin's on_post_build at -100). On the default language's build it keeps
the root 404.html; on any other language's build it moves the 404.html that build just wrote to
<locale>/404.html and puts the default one back. It fails the build rather than guess: a page it
expected and did not find, or a second language build seen before the default one, stops mkdocs.
"""

import pathlib

from mkdocs.exceptions import PluginError

_default_404: bytes | None = None


def _default_language(config) -> str:
    i18n = config.plugins.get("i18n")
    if i18n is None:
        raise PluginError("i18n_404 hook: the i18n plugin is not configured")
    return i18n.default_language


def on_pre_build(config) -> None:
    global _default_404
    if config.theme["language"] == _default_language(config):
        _default_404 = None             # a new build (mkdocs serve rebuilds) starts clean


def on_post_build(config) -> None:
    global _default_404
    site = pathlib.Path(config.site_dir)
    page = site / "404.html"
    language = config.theme["language"]
    if not page.is_file():
        raise PluginError(f"i18n_404 hook: no 404.html after the '{language}' build")
    if language == _default_language(config):
        _default_404 = page.read_bytes()
        return
    if _default_404 is None:
        raise PluginError(f"i18n_404 hook: the '{language}' build ran before the default one")
    target = site / language / "404.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(page.read_bytes())
    page.write_bytes(_default_404)
