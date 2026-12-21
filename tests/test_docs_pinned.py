"""The documentation build is pinned by hash, like the release chain.

docs/requirements.txt is what the CI `docs` job and contrib/docs-site/Dockerfile install. Every
package in it, the ones mkdocs pulls included, carries a sha256, and both install it with
`--require-hashes`, so a moved release on PyPI cannot change what builds the site. The pins it
shares with .github/test-requirements.txt agree, so the CI job can install both files at once.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
REQ = ROOT / "docs" / "requirements.txt"
PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)")


def _entries(path):
    """[(name, version, [hashes])] of a pip-compile style file."""
    out, cur = [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = PIN.match(line)
        if m:
            cur = (m.group(1).lower(), m.group(2), [])
            out.append(cur)
        elif cur and line.strip().startswith("--hash=sha256:"):
            cur[2].append(line.strip())
        elif line.strip() and not line.lstrip().startswith("#") and not m:
            assert line.startswith(" "), f"{path.name}: unpinned line {line!r}"
    return out


def test_every_docs_requirement_is_pinned_with_a_hash():
    entries = _entries(REQ)
    names = {n for n, _, _ in entries}
    assert {"mkdocs", "mkdocs-material", "pymdown-extensions", "markdown"} <= names
    assert all(h for _, _, h in entries), [n for n, _, h in entries if not h]


def test_shared_pins_agree_with_the_test_requirements():
    docs = {n: v for n, v, _ in _entries(REQ)}
    test = {n: v for n, v, _ in _entries(ROOT / ".github" / "test-requirements.txt")}
    clash = {n: (docs[n], test[n]) for n in docs.keys() & test.keys() if docs[n] != test[n]}
    assert not clash, clash


def test_the_docs_job_and_the_image_install_with_require_hashes():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = ci[ci.index("\n  docs:"):]
    assert "--require-hashes" in job and "-r docs/requirements.txt" in job
    docker = (ROOT / "contrib" / "docs-site" / "Dockerfile").read_text(encoding="utf-8")
    assert "pip install --no-cache-dir --require-hashes -r docs/requirements.txt" in docker
