"""The probe banner on the two home pages, placed the same way in both languages.

The banner (docs/assets/brand/probe-banner.png, the one the README shows) sits directly under the
title of docs/index.md and docs/index.fr.md, before anything else on the page. This test holds:

  - each home page carries it once, as the first block after the H1, with its own alt text in the
    page's language (the French one says "Bannière");
  - its width and height attributes are the PNG's own, read from the IHDR chunk, so the browser
    reserves the right box before the bytes arrive and a redrawn banner with another ratio fails
    here instead of being squeezed on the page;
  - it is loaded eagerly (it is above the fold) and carries the esp-banner class;
  - board.css scales that class to the text column with its ratio kept (width 100%, height auto),
    and puts no shadow, glow or rounded corner on it: the 1px rule of every PNG is its only edge.
"""

import pathlib
import re
import struct

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
BANNER = DOCS / "assets" / "brand" / "probe-banner.png"
CSS = (DOCS / "assets" / "brand" / "board.css").read_text(encoding="utf-8")

IMG = re.compile(r"!\[(?P<alt>[^\]]+)\]\((?P<src>[^)\s]*probe-banner\.png)\)\{(?P<attrs>[^}]*)\}")


def png_size(path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", f"{path}: not a PNG"
    return struct.unpack(">II", data[16:24])


def first_block_after_h1(text):
    body = text.split("\n---\n", 1)[1] if text.startswith("---\n") else text
    h1 = re.search(r"^# .+\n", body, re.M)
    assert h1, "no H1"
    return body[h1.end():].lstrip("\n").split("\n\n", 1)[0]


@pytest.mark.parametrize("page,alt_word", [("index.md", "banner"), ("index.fr.md", "Bannière")])
def test_the_banner_is_the_first_thing_under_the_title(page, alt_word):
    text = (DOCS / page).read_text(encoding="utf-8")
    assert len(re.findall(r"probe-banner\.png", text)) == 1, page
    block = first_block_after_h1(text)
    m = IMG.fullmatch(block.strip())
    assert m, f"{page}: the block under the H1 is not the banner: {block[:80]!r}"
    assert (DOCS / m["src"]).resolve() == BANNER.resolve(), m["src"]
    assert alt_word in m["alt"] and "probe.espilon.net" in m["alt"], m["alt"]

    attrs = m["attrs"]
    width, height = png_size(BANNER)
    assert re.search(rf'\bwidth="{width}"', attrs) and re.search(rf'\bheight="{height}"', attrs), \
        f"{page}: width/height must be the PNG's {width}x{height}: {attrs!r}"
    assert 'loading="eager"' in attrs and ".esp-banner" in attrs, attrs


def test_the_banner_scales_with_the_column_and_stays_flat():
    rules = [body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS) if "esp-banner" in sel]
    assert rules, "no esp-banner rule in board.css"
    decls = " ".join(rules)
    assert re.search(r"\bwidth:\s*100%", decls) and re.search(r"\bheight:\s*auto", decls), decls
    for banned in ("box-shadow", "filter", "border-radius", "object-fit"):
        assert banned not in decls, banned
    png = [body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)
           if re.search(r'img\[src\$="\.png"\]', sel)]
    assert any("1px solid var(--rule)" in body for body in png), "the PNG rule lost its 1px border"


def test_the_placement_check_sees_a_moved_banner():
    text = (DOCS / "index.md").read_text(encoding="utf-8")
    block = first_block_after_h1(text)
    moved = text.replace(block + "\n\n", "", 1).replace("## What it does", block + "\n\n## What it does", 1)
    assert not IMG.fullmatch(first_block_after_h1(moved).strip())
