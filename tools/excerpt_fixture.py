#!/usr/bin/env python3
"""Reduce a recorded connector fixture to an excerpt that is safe to commit.

A fixture's job is to prove the connector finds the right *fields* in real
markup. It does not need to carry whole job adverts to do that, and it should
not: `connectors/` is a public library of crawlers, and an advert body is the
board's content, not ours. Only the crawler belongs in the repository.

**The edit is made in the raw bytes, never through a parse-and-reserialise.**
Round-tripping the page through `lxml` would silently repair whatever the
server got wrong — unclosed tags, stray end tags, quoting the spec does not
allow — and repaired markup is exactly what a fixture must not be. The repo's
own parser implements no HTML5 tree-repair rules, so a fixture that arrived
pre-repaired would stop testing the thing it exists to test. Everything
outside the truncated spans is therefore byte-identical to what the server
sent.

Two structures are preserved even where truncated:

* the body's nested `<p>`/`<ul>` children, so nesting is still exercised;
* the listing teaser's trailing ellipsis, which is how the connector's own
  test tells a preview from a full body.

Run it after recording, before committing, then re-run
`tools/annotate_connector_fixture.py` — the expectation is derived from the
bytes actually kept.

Usage:
    python tools/excerpt_fixture.py connectors/trabajos_es
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from integral.connectors import load_connector

TEASER_CHARS = 120
BODY_CHARS = 300
BODY_LIST_ITEMS = 2
MARKER = "<p>[fixture excerpt — body truncated, see meta.yaml]</p>"

_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
# The containers this touches hold no nested <div>, checked before use, so a
# non-greedy match to the next close tag is exact.
_CHILD = re.compile(r"<(p|ul)\b[^>]*>.*?</\1>", re.S | re.I)
_ITEM = re.compile(r"<li\b[^>]*>.*?</li>", re.S | re.I)
_CLASS = re.compile(r"\.([\w-]+)")
# The first `tag.class` the selector names; the tag is optional (`.body`).
_TARGET = re.compile(r"(?:^|[\s>+~])([A-Za-z][\w-]*)?\.([\w-]+)")


def visible(html: str) -> str:
    return _WS.sub(" ", _TAGS.sub(" ", html)).strip()


def _spans(raw: str, css_class: str, tag: str | None = None) -> list[tuple[int, int, str]]:
    """(start, end, inner) for every `<tag class="…">…</tag>` with that class.

    `tag` is the element the connector's own selector names (`aside.x` is an
    `<aside>`); with none named, any element carrying the class is a target.
    """
    name = re.escape(tag) if tag else r"[A-Za-z][\w-]*"
    found = []
    # The class list is split rather than pattern-matched, because a board that
    # ships one class per container is not the general case: `es.talent.com`
    # serves `class="sc-f4dbceab-10 fRvput"`, where the selector names the first
    # of two and a regex anchored on the closing quote finds nothing at all —
    # silently, since a span that does not match is simply not excerpted.
    #
    # `class` is also not the first attribute in the general case, and the same
    # silence hid that: `builtin_en` serves the advert body as
    # `<div data-… id="job-post-body-…" class="… html-parsed-content">`, which a
    # pattern anchored on `<div class=` cannot see, so that fixture could not be
    # re-excerpted at all. `(?=[\s>])` keeps `<divider>` out, and requiring
    # whitespace before `class` keeps `data-class` out. Either quote is valid
    # HTML, and `factorial_es` serves `class='styledText'`.
    opener = re.compile(rf"""<({name})(?=[\s>])[^>]*?\sclass=(?:"([^"]*)"|'([^']*)')[^>]*>""", re.I)
    for match in opener.finditer(raw):
        if css_class not in (match.group(2) or match.group(3) or "").split():
            continue
        close = raw.lower().find(f"</{match.group(1).lower()}>", match.end())
        if close != -1:
            found.append((match.end(), close, raw[match.end() : close]))
    return found


def excerpt_teaser(inner: str) -> str | None:
    text = visible(inner)
    if len(text) <= TEASER_CHARS:
        return None
    return "\n" + text[:TEASER_CHARS].rsplit(" ", 1)[0] + " ...\n"


def excerpt_body(inner: str) -> str | None:
    kept: list[str] = []
    running = 0
    took_list = False
    cut = False
    for child in _CHILD.finditer(inner):
        html = child.group(0)
        if running < BODY_CHARS:
            kept.append(html)
            running += len(visible(html))
        elif child.group(1).lower() == "ul" and not took_list:
            all_items = _ITEM.findall(html)
            kept.append("<ul>" + "".join(all_items[:BODY_LIST_ITEMS]) + "</ul>")
            took_list = True
            cut = cut or len(all_items) > BODY_LIST_ITEMS
        else:
            cut = True
    # The marker says "truncated", so it is written only over a body that lost
    # something; a single long `<p>` kept whole is not an excerpt of anything.
    if not kept or not cut:
        return None
    return "\n" + "\n".join([*kept, MARKER]) + "\n"


def _after_text_spans(raw: str, label: str) -> list[tuple[int, int, str]]:
    """(start, end, inner) for each `<div>` whose previous element's text is `label`.

    The raw-bytes twin of `after_text` (see `FieldSelector`): the label is the
    whole text of the element right before the `<div>`, so a class on the `<div>`
    — which is why `after_text` exists — is not needed to find it.
    """
    words = r"\s+".join(re.escape(word) for word in label.split())
    found = []
    pattern = rf"<(\w+)\b[^>]*>\s*{words}\s*</\1>\s*<div(?=[\s>])[^>]*>"
    for match in re.finditer(pattern, raw):
        close = raw.find("</div>", match.end())
        if close != -1:
            found.append((match.end(), close, raw[match.end() : close]))
    return found


def _locate(
    raw: str, after_text: str | None, tag: str | None, css_class: str | None
) -> list[tuple[int, int, str]]:
    """The field's container spans: by its anchor label if it has one, else its tag.class."""
    if after_text is not None:
        return _after_text_spans(raw, after_text)
    assert css_class is not None  # noqa: S101  type narrowing / invariant, not input validation
    return _spans(raw, css_class, tag)


def excerpt_package(package: Path) -> dict[str, int]:
    connector = load_connector(package)
    fixture = package / "fixture"
    changed: dict[str, int] = {}

    plan = [("list.html", connector.list.fields.get("text"), excerpt_teaser, "list_teasers")]
    if connector.detail is not None:
        plan.append(
            ("detail.html", connector.detail.fields.get("text"), excerpt_body, "detail_bodies")
        )

    for filename, field, rewrite, label in plan:
        path = fixture / filename
        if not path.exists() or field is None:
            continue
        if field.after_text is not None:
            tag, css_class = None, None
        else:
            target = _TARGET.search(field.css)
            if target is None:
                raise SystemExit(
                    f"{filename}: {field.css!r} names no class to locate in the raw bytes"
                )
            tag, css_class = target.group(1), target.group(2)
        # newline="" — not read_text(). Universal-newline translation turns a
        # server's CRLF into LF on the way in, so a round-trip through
        # read_text/write_text silently rewrites every line ending in the file.
        # This tool's whole claim is that everything outside an excerpted span
        # is the bytes the server sent; a normalised line ending is exactly the
        # kind of quiet repair the raw-bytes approach exists to avoid.
        with path.open(encoding="utf-8", newline="") as handle:
            raw = handle.read()
        count = 0
        spans = _locate(raw, field.after_text, tag, css_class)
        if not spans:
            # Located nothing is a failure, not "nothing needed cutting": the
            # tool would report success and the fixture would ship whole (T264).
            raise SystemExit(
                f"{filename}: nothing found for {field.css!r}"
                f"{f' after {field.after_text!r}' if field.after_text else ''}"
                " — nothing was located, so nothing was excerpted"
            )
        # Right to left, so each replacement leaves earlier offsets valid.
        for start, end, inner in reversed(spans):
            replacement = rewrite(inner)
            if replacement is None:
                continue
            raw = raw[:start] + replacement + raw[end:]
            count += 1
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(raw)
        changed[f"{label}_excerpted"] = count

    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("package", type=Path)
    args = ap.parse_args()
    before = {p.name: p.stat().st_size for p in (args.package / "fixture").iterdir()}
    changed = excerpt_package(args.package)
    after = {p.name: p.stat().st_size for p in (args.package / "fixture").iterdir()}
    print(changed)
    for name in sorted(before):
        print(f"  {name}: {before[name]} -> {after[name]} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
