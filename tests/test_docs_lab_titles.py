"""Every link to an Espilon Learn lab carries the lab's title on Learn.

A player looks a lab up by its name in the Learn catalogue: "CAN UDS unlock" finds nothing when the
lab is called "CAN UDS Security Access". tests/lab_titles.tsv holds the title of each lab the docs
link to, read from the lab definitions of Espilon-Challenges; this test refuses a link whose text is
not that title, and a link to a lab the table does not know.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
LINK = re.compile(r"\[([^\]]+)\]\(https://learn\.espilon\.net/learn/labs/([a-z0-9-]+)\)")


def titles():
    rows = {}
    for line in (ROOT / "tests" / "lab_titles.tsv").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            slug, title = line.split("\t")
            rows[slug] = title
    return rows


def pages():
    docs = [p for p in (ROOT / "docs").rglob("*.md") if "design" not in p.parts]
    return docs + [ROOT / "README.md"]


def links(text):
    """(label with its line breaks folded, slug) for each lab link of `text`."""
    return [(" ".join(m.group(1).split()), m.group(2)) for m in LINK.finditer(text)]


def test_the_table_holds_the_labs_the_docs_link_to():
    assert len(titles()) == 9


def test_every_lab_link_carries_the_learn_title():
    known = titles()
    bad, seen = [], set()
    for p in pages():
        for label, slug in links(p.read_text(encoding="utf-8")):
            seen.add(slug)
            if slug not in known:
                bad.append(f"{p.relative_to(ROOT)}: a lab the table does not know: {slug}")
            elif label != known[slug]:
                bad.append(f"{p.relative_to(ROOT)}: [{label}] for {slug}, Learn calls it "
                           f"{known[slug]!r}")
    assert not bad, "\n".join(bad)
    assert seen == set(known), set(known) - seen


def test_the_check_sees_a_wrong_title():
    text = "[CAN UDS unlock](https://learn.espilon.net/learn/labs/lab-can-uds-unlock)"
    assert links(text) == [("CAN UDS unlock", "lab-can-uds-unlock")]
    assert links("[a\n  b](https://learn.espilon.net/learn/labs/x)") == [("a b", "x")]
