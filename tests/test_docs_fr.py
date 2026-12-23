"""The French pages: four of them, accented for real, and honest about the rest being English.

Decision D11: English everywhere, French on the home page, Install, Your first target and The shell, as
`<page>.fr.md` next to the English page (mkdocs-static-i18n). French text without its accents is a
defect a reader sees at once, and one a quick read misses: the check is programmatic and word by
word. For a list of common accented words, the form stripped of its accents must not appear as a
word anywhere in the prose (code blocks and inline code are left out, they are commands); and each
page must carry accented letters at all, so a page stripped wholesale cannot pass on words the
list does not hold.
"""

import pathlib
import re
import unicodedata

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
FR_PAGES = ["index.fr.md", "getting-started/install.fr.md", "getting-started/first-target.fr.md",
            "getting-started/shell.fr.md"]

# Common words whose accent-less spelling is not another French word (so `a`/`à`, `ou`/`où`,
# `la`/`là` and `installe`/`installé` are not here: both spellings exist).
ACCENTED = """
déjà démarrer première premier étape étapes système réseau données créer accès vérifier vérifiez
dépôt fenêtre même très après écrire écrit matériel règle être
périphérique sécurité début dernière dernier caractéristique hexadécimal réponse requête référence
numéro français priorité échoue échec échouer intégrée mémoire détails détaille dissèque cœur
régime séance publiée sélecteur exécuter exécute déjà élément éléments propriétaire généré générés
bibliothèque à-dire spécifique précédente précédent problème problèmes clé clés modèle
paramètre paramètres expérimental validé témoin méthode réel réelle réels réelles prêt prête
""".split()


def _strip(word):
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c))


def _prose(text):
    text = re.sub(r"```.*?```", " ", text, flags=re.S)       # fenced code
    text = re.sub(r"`[^`\n]*`", " ", text)                    # inline code
    text = re.sub(r"\{#[^}]*\}", " ", text)                   # heading anchors (English on purpose)
    text = re.sub(r"\]\([^)]*\)", "]", text)                  # link targets
    return text


def stripped_words(text):
    """The accent-less spellings of ACCENTED words found in the prose of `text`."""
    words = set(re.findall(r"[\w'-]+", _prose(text).lower()))
    return sorted({_strip(w) for w in ACCENTED} & words - set(ACCENTED))


@pytest.mark.parametrize("page", FR_PAGES)
def test_each_french_page_exists_next_to_its_english_one(page):
    fr = DOCS / page
    assert fr.is_file() and (DOCS / page.replace(".fr.md", ".md")).is_file()
    text = " ".join(fr.read_text(encoding="utf-8").split())
    assert "en anglais" in text and "en français" in text      # says which pages are French


@pytest.mark.parametrize("page", FR_PAGES)
def test_no_accent_is_missing_word_by_word(page):
    text = (DOCS / page).read_text(encoding="utf-8")
    assert stripped_words(text) == [], f"{page}: accents missing on {stripped_words(text)}"


@pytest.mark.parametrize("page", FR_PAGES)
def test_each_page_carries_accents_at_all(page):
    prose = _prose((DOCS / page).read_text(encoding="utf-8"))
    accented = sum(1 for c in prose if c in "éèêàâùûôîïçœÉÈÀ")
    assert accented >= 20, f"{page}: {accented} accented letters"


def test_only_these_pages_are_french():
    assert sorted(p.relative_to(DOCS).as_posix() for p in DOCS.rglob("*.fr.md")) == sorted(FR_PAGES)


def test_the_site_builds_both_languages_with_a_selector():
    conf = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert "- i18n:" in conf and "docs_structure: suffix" in conf and "fallback_to_default: true" in conf
    assert "locale: fr" in conf and "reconfigure_material: true" in conf    # the EN/FR selector


def test_the_check_sees_a_stripped_page():
    text = "Il faut deja verifier le reseau avant la premiere etape. `deja` en code passe."
    assert stripped_words(text) == ["deja", "etape", "premiere", "reseau", "verifier"]
    assert stripped_words(_strip(" ".join(ACCENTED))) != []


# The French search words of the English pages (front matter `search_fr`, contrib/docs-site/hooks/
# i18n_search.py): French too, accented for real, checked word by word.
SEARCH_ACCENTED = ACCENTED + """
débit série simulé démonstration écriture maillé débogage sécurisé démarrage télécommande fréquence
testé déployer expérimental fréquentes nouveautés
""".split()


def _search_words():
    out = {}
    for page in sorted(DOCS.rglob("*.md")):
        head = page.read_text(encoding="utf-8").split("\n---\n", 1)[0]
        m = re.search(r"^search_fr: (.+)$", head, re.M)
        if m:
            out[page.relative_to(DOCS).as_posix()] = m.group(1)
    return out


def test_the_french_search_words_carry_their_accents():
    words = _search_words()
    assert len(words) >= 20, words
    for page, line in words.items():
        found = set(re.findall(r"[\w'-]+", line.lower()))
        stripped = sorted({_strip(w) for w in SEARCH_ACCENTED} & found - set(SEARCH_ACCENTED))
        assert not stripped, (page, stripped)
    accented = " ".join(words.values())
    for word in ("débit", "série", "matériel", "mémoire", "démarrage", "télécommande"):
        assert word in accented, word


def test_the_search_word_check_sees_a_stripped_word():
    found = {"debit", "serie"}
    assert sorted({_strip(w) for w in SEARCH_ACCENTED} & found - set(SEARCH_ACCENTED)) == ["debit", "serie"]
