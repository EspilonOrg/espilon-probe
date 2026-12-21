"""A documentation path a code comment cites exists, and so does the section it names.

Comments in src/, tests/, conformance/ and scripts/ point readers at `docs/....md`, often at a
numbered section. When a page moves or is rewritten, those pointers rot silently; this test fails
instead. It reads a path written on one line (`docs/design/can-framed.md section 4.2`); a path split
across two comment lines is not seen, which this docstring states rather than assumes.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Test files whose docs paths are fixtures written to a temporary tree, not references.
FIXTURES = {"tests/test_doc_refs_in_code.py", "tests/test_docs_no_device_identifiers.py"}
REF = re.compile(r"(docs/[\w./-]+?\.md)(?:[,)]?\s+sections?\s+([\d.]+(?:(?:,\s*|\s+and\s+)[\d.]+)*))?")


def refs(root):
    """[(file, line, doc path, [sections])] of every cited docs path."""
    out = []
    for d in ("src", "tests", "conformance", "scripts"):
        for f in sorted((root / d).rglob("*.py")):
            if f.relative_to(root).as_posix() in FIXTURES:
                continue
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                for m in REF.finditer(line):
                    secs = re.split(r",\s*|\s+and\s+", m.group(2)) if m.group(2) else []
                    out.append((f.relative_to(root).as_posix(), n, m.group(1),
                                [s.rstrip(".") for s in secs]))
    return out


def headings(page):
    """The section numbers a markdown page has: `## 4.` / `### 4.2` style headings, and the
    numbered items of a top-level section (`1.` under `## 0.` is section 0.1)."""
    found, top = set(), None
    for line in page.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^#{2,4}\s+(\d+(?:\.\d+)*)\.?\s", line)
        if m:
            found.add(m.group(1))
            if line.startswith("## "):
                top = m.group(1)
            continue
        item = re.match(r"^(\d+)\.\s", line)
        if item and top is not None:
            found.add(f"{top}.{item.group(1)}")
    return found


def problems(root):
    bad = []
    for f, n, path, secs in refs(root):
        page = root / path
        if not page.is_file():
            bad.append(f"{f}:{n}: {path} does not exist")
            continue
        have = headings(page)
        bad += [f"{f}:{n}: {path} has no section {s}" for s in secs if s not in have]
    return bad


def test_every_cited_doc_and_section_exists():
    assert refs(ROOT), "the scan found no reference at all"
    bad = problems(ROOT)
    assert not bad, "\n".join(bad)


def test_a_moved_page_or_a_missing_section_is_caught(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\n## 3. Three\n\n### 3.1 Sub\n\n1. item\n",
                                            encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text(
        "# see docs/a.md section 3.1\n"
        "# see docs/a.md sections 3, 4\n"
        "# see docs/a.md section 3.1 and 3.1\n"
        "# see docs/gone.md\n", encoding="utf-8")
    for d in ("tests", "conformance", "scripts"):
        (tmp_path / d).mkdir()
    assert problems(tmp_path) == ["src/m.py:2: docs/a.md has no section 4",
                                  "src/m.py:4: docs/gone.md does not exist"]
