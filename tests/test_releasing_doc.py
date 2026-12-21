"""RELEASING.md says what is true of the public repository, and names roles, not a gender.

The pre-publication audit (section 5.4) found it twice saying the public repository's five pull
requests were open and had to be closed at G1: all five were already merged (#1, #3, #4, #5) or
closed (#2), checked on GitHub 2026-12-20. The eighth docs review noted the operator and the
president written "his" and "himself": the document describes roles, whoever holds them.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEXT = (ROOT / "RELEASING.md").read_text(encoding="utf-8")
FLAT = " ".join(TEXT.split())


def test_no_gendered_pronoun_for_a_role():
    found = re.findall(r"\b(?:he|him|his|himself|she|her|hers|herself)\b", TEXT, flags=re.I)
    assert not found, found


def test_the_public_pull_requests_are_not_said_to_be_open():
    assert not re.search(r"\bopen pull requests?\b", FLAT, flags=re.I)
    assert "none open (#1, #3, #4 and #5 merged, #2 closed without merging)" in FLAT
    assert "No pull request needs closing" in FLAT
