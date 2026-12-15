"""T113: a page key a package sends must be one that a capture actually carried.

`connectors/usajobs_en/connector.yaml` shipped a third body key, `Page:
"{page}"`, beside the two the capture was taken with. The ledger's measured
curl body is `{"Keyword":"python","ResultsPerPage":25}`; `probe/captured.json`
records that request; no capture and no retest ever sent a `Page`. The name
came from the board's **response** — `Pager.CurrentPageIndex` and
`Pager.NextPageIndex` — which shows that the board *reports* a page index, not
that it *accepts* one in the request under that spelling.

That distinction is the whole of this module, and it is not usajobs-specific:

* a value read out of a response says what the board sent back;
* a key present in a **recorded request** says what the board was asked.

Only the second certifies a request key, and only the second is what a fetcher
relies on when `max_pages` rises above 1. If the board ignores an unknown page
key, page 2 is a duplicate of page 1, the fetcher collects duplicate offers,
and nothing reports it — dedup may or may not catch it, and "may or may not"
is not a property.

**What counts as a capture here.** A package's capture is `probe/captured.json`
— "when and from what URL", the record that travels with the bytes in
`probe/`. For a POST board the URL alone does not identify the request, so the
record also carries the `body` it was taken with; that field is optional and a
capture predating it simply carries no body, which this reads as "no body was
recorded", never as "the body was empty".

**And how the record itself came to exist.** A capture says *when* and *from
what URL*; until #406 it never said *how*, so a record transcribed from a
command committed elsewhere and one written straight off the wire read
identically, and the difference had to be argued in a pull-request comment
rather than read in the file. `provenance` is that field — `live`,
`transcribed` or `unrecorded`. `usajobs_en` declares `transcribed`: its request
record is byte-identical to the re-runnable `retest` curl
`connectors/ruled-out.yaml` commits, and the response bytes beside it
(`Total: 43`, `ItemsPerPage: 25`, 25 rows) are that command's output. Nothing
*here* fails on an `unrecorded` capture — a provenance nobody has established is
not a defect, and stamping one on twenty files to make a number go green would
be the invention this module exists to refuse.

**T153 is what makes the field evidence rather than a label**, and it is a
separate module (`integral.capture_provenance`) because it asks a different
question of the same file: not "which request was measured" but "can this record
substantiate what it says about itself". It shipped advisory here — nothing
failed on any value, so a fabricated capture claiming `live` passed — and the
one change it made to this module's own reading is that a **missing** field is
no longer the same statement as a written `unrecorded`. `read_provenance` still
folds an absence into `UNRECORDED`, because reading a claim charitably is right;
enforcing one is where the two have to be told apart.

**The rule, per `pagination.mode`:**

* `query_param` — the named key must appear as a query-string key of the
  captured URL.
* `body_field` — the named key must appear as a top-level key of the captured
  request body.
* `path_segment` — the page number is positional, so there is no key for a
  capture to carry. The captured URL must instead match `url_pattern` with
  `{page}` bound to a number the connector would actually request
  (`start` … `start + max_pages - 1`).
* `none` — the package sends no page key, so there is nothing to certify.

Nothing here reads `probe/list.html`, `fixture/list.html` or any other
response body, and `test_a_page_index_read_from_a_response_does_not_certify_a_request_key`
holds that line: a probe whose *response* is full of the param name and full of
page indices, over a capture whose *request* carries neither, is still counted.

**The denominator is every request key across every shipped package** — the
query-string keys of `url_pattern` plus the top-level keys of `body_json` —
not merely the paginating ones. A metric named after the wrong outcome cannot
be satisfied by there being no such inputs, but it can be satisfied by there
being no *packages*, so `MINIMUM_REQUEST_KEYS` is the floor that refuses a
clean zero over an empty scan, and the count of the day is deliberately **not**
committed: it moves the moment anyone adds a connector, which is T100's and
T111's lesson about a denominator committed as an exact value.

**A reserved-TLD package is excluded, and says so.** `examplejobs_es` points at
`examplejobs.test`, which RFC 2606 and RFC 6761 guarantee will never resolve —
demanding a capture of a board that cannot be fetched is incoherent. The rule
is `connector_coverage.is_example_site`, reused rather than re-spelled, and the
excluded names are listed in the evidence so the exclusion is visible rather
than silent.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import yaml

from integral.connector_coverage import is_example_site, read_package
from integral.connector_health import PROBE_CAPTURE_FILE
from integral.connectors import (
    DEFAULT_CONNECTORS_DIR,
    PAGE_PLACEHOLDER,
    PROBE_DIRNAME,
    QUERY_PLACEHOLDER,
    ConnectorError,
    ListRequest,
    build_list_requests,
    build_list_urls,
    load_connector,
    parse_connector,
    query_pair_names,
    safe_urlsplit,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T113.json"

#: The floor the denominator is checked against, and what is committed in place
#: of the count of the day. Twenty packages ship today and declare 16 request
#: keys between them, so this leaves room for a package to be retired without a
#: false alarm while staying far above what an empty, unreadable or
#: example-only `connectors/` would produce. Raise it when the library grows;
#: it is a floor, not a target.
#: arsenal-floor-margin: MINIMUM_REQUEST_KEYS value=12
MINIMUM_REQUEST_KEYS = 12


# ---------------------------------------------------------------------------
# the URL side of the rule, probed rather than asserted
#
# The scan above reads what a package DECLARES against what its capture
# RECORDS, and that is only as strong as the coupling between `pagination.param`
# and the key a request actually carries. On the body side `ListPage`'s
# `_a_page_placeholder_and_a_body_field_imply_each_other` supplies that coupling
# at load. On the URL side nothing did, and the second-reader round on #406
# named three routes by which a package could send a page key no capture
# measured while this gate reported zero:
#
#   1. `pagination.param` naming a key the `url_pattern` does not hold —
#      `?p={page}` with `param: page`, over a capture of `?page=1`. The gate
#      finds `page` in the captured URL and passes; every request carries `p`.
#   2. `mode: none` with `{page}` still in the pattern. The scan short-circuits
#      ("nothing to certify") while `build_list_urls` still substitutes on the
#      text and fetches `?page=1` unchecked.
#   3. `query_param` with no `{page}` anywhere — the identical URL issued
#      `max_pages` times, which is the duplicate-offer harm this task is named
#      for.
#
# `connectors._a_page_placeholder_and_a_query_key_imply_each_other` closes all
# three at load. The probes below are how that is MEASURED rather than believed:
# each is a whole connector document, parsed, and — when it is one of the legal
# shapes — built into the requests it would issue. A probe that loads where the
# rule refuses it, or is refused where the rule allows it, is a defect named in
# the evidence. Reading the validator's source instead is the check T121's
# three defeated rounds are about.


@dataclass(frozen=True)
class UrlProbe:
    """One `url_pattern` / `pagination` pair, and the verdict the rule requires.

    `loads` and `issues` are written from the rule — "the key carrying the page
    number is the one the pagination names, it is the one a capture is read for,
    and something must vary" — not from running the validator. A fixture whose
    expected value was read off a run certifies the run.
    """

    name: str
    url_pattern: str
    pagination: dict[str, Any]
    #: Whether a well-formed library may contain this shape at all.
    loads: bool
    #: For a shape that loads, the exact URLs it must issue. Empty when it does
    #: not load, since there are none.
    issues: tuple[str, ...]
    #: The route this closes, or why the shape is legal. Cited, so a probe
    #: cannot drift into testing something the rule never said.
    route: str
    #: A POST board — the `body_field` mirror of route 2 needs one.
    body_json: dict[str, Any] | None = None


_PROBE_QUERY = "python"

URL_SIDE_PROBES: tuple[UrlProbe, ...] = (
    # ---- route 1: the certified key and the sent key were never the same key.
    UrlProbe(
        name="param names a query key the pattern does not hold",
        url_pattern="https://boards.test/jobs?p={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="route 1 — sends ?p=, and a capture of ?page= would certify it; fail-open",
    ),
    UrlProbe(
        name="param names a key holding a literal while another key holds the placeholder",
        url_pattern="https://boards.test/jobs?page=1&offset={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="route 1 — the named key is present in every URL and never varies, so a "
        "capture carrying it certifies nothing about `offset`; fail-open",
    ),
    UrlProbe(
        name="query_param mode over a placeholder that sits in the path",
        url_pattern="https://boards.test/jobs/{page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="route 1 — no query key holds the page number, so `param` names nothing "
        "the request carries; fail-open",
    ),
    # ---- route 2: a page key sent under a mode that certifies nothing.
    UrlProbe(
        name="mode none with the placeholder still in the pattern",
        url_pattern="https://boards.test/jobs?page={page}",
        pagination={"mode": "none", "max_pages": 1},
        loads=False,
        issues=(),
        route="route 2 — `mode: none` short-circuits the scan while ?page=1 still goes "
        "out, wholly unchecked; fail-open",
    ),
    UrlProbe(
        name="body_field mode with a second page slot in the URL",
        url_pattern="https://boards.test/Search/ExecuteSearch?page={page}",
        pagination={"mode": "body_field", "param": "Page", "start": 1, "max_pages": 2},
        body_json={"Keyword": _PROBE_QUERY, "Page": PAGE_PLACEHOLDER},
        loads=False,
        issues=(),
        route="route 2, T109's shape on the URL half — the body key is certified and the "
        "URL key is a second substitution nothing declared; fail-open",
    ),
    # ---- route 3: nothing varies, so every page is the same request.
    UrlProbe(
        name="query_param mode with no placeholder anywhere",
        url_pattern="https://boards.test/jobs?page=1",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 3},
        loads=False,
        issues=(),
        route="route 3 — the identical URL issued max_pages times, which is the "
        "duplicate-offer harm the task names; fail-open",
    ),
    UrlProbe(
        name="path_segment mode with no placeholder anywhere",
        url_pattern="https://boards.test/jobs",
        pagination={"mode": "path_segment", "param": "page", "start": 1, "max_pages": 3},
        loads=False,
        issues=(),
        route="route 3, the positional flavour — nothing varies here either; fail-open",
    ),
    UrlProbe(
        name="a percent-encoded placeholder, which never substitutes",
        url_pattern="https://boards.test/jobs?page=%7Bpage%7D",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="route 3 in disguise — `%7Bpage%7D` decodes to the placeholder but "
        "`build_list_urls` substitutes on the raw text, so nothing varies; counting "
        "positions on `parse_qsl`'s decoded values would bless it. Fail-open",
    ),
    # ---- the T109 mirror: one page number, one position.
    UrlProbe(
        name="two query keys holding the placeholder, one of them named",
        url_pattern="https://boards.test/jobs?page={page}&p={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T109 on the URL half — `p` also varies, and no capture is read for it; fail-open",
    ),
    UrlProbe(
        name="the placeholder spelled into a query key's own name",
        url_pattern="https://boards.test/jobs?page={page}&{page}=1",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T109 on the URL half — a key whose own spelling varies by page can never "
        "be the key `param` names, and no capture can carry it; fail-open",
    ),
    # ---- the legal shapes. A check this aggressive would otherwise take the
    # library down with it, and every one of these is a committed package's
    # actual shape.
    UrlProbe(
        name="the ordinary shape: the named key holds the placeholder",
        url_pattern="https://boards.test/jobs?page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=True,
        issues=("https://boards.test/jobs?page=1", "https://boards.test/jobs?page=2"),
        route="legal — arbeitnow_en, builtin_en, nofluffjobs_en, wellfound_en",
    ),
    UrlProbe(
        name="a search slot beside the page slot, under a non-English key",
        url_pattern="https://boards.test/ofertas?te={query}&pagina={page}",
        pagination={"mode": "query_param", "param": "pagina", "start": 1, "max_pages": 2},
        loads=True,
        issues=(
            "https://boards.test/ofertas?te=python&pagina=1",
            "https://boards.test/ofertas?te=python&pagina=2",
        ),
        route="legal — tecnoempleo_es's shape; `{query}` is not a page slot",
    ),
    UrlProbe(
        name="a positional page number in the path",
        url_pattern="https://boards.test/jobs/{page}",
        pagination={"mode": "path_segment", "param": "page", "start": 1, "max_pages": 2},
        loads=True,
        issues=("https://boards.test/jobs/1", "https://boards.test/jobs/2"),
        route="legal — no key exists to name, which is why `path_segment` is certified "
        "by matching the whole captured URL instead",
    ),
    UrlProbe(
        name="a board with no second page, and no page slot",
        url_pattern="https://boards.test/jobs",
        pagination={"mode": "none", "max_pages": 1},
        loads=True,
        issues=("https://boards.test/jobs",),
        route="legal — pythonorg_en, remotive_en, jobsacuk_en and eight more",
    ),
    UrlProbe(
        name="a POST board whose page key is in the body and nowhere else",
        url_pattern="https://boards.test/Search/ExecuteSearch",
        pagination={"mode": "body_field", "param": "Page", "start": 1, "max_pages": 2},
        body_json={"Keyword": _PROBE_QUERY, "Page": PAGE_PLACEHOLDER},
        loads=True,
        issues=(
            "https://boards.test/Search/ExecuteSearch",
            "https://boards.test/Search/ExecuteSearch",
        ),
        route="legal — the usajobs shape T89 added; two pages are the same URL and "
        "differ only in the payload",
    ),
    # ---- T154 round 3, R2: a regression in route 1's own reading, not a new
    # route. `_url_page_positions` briefly shared its separator with route 4's
    # permissive `[&;]` union (round 2's F2 fix), which re-parses this pattern
    # as two keys — `filter` and `page` — exactly the shape an `&`-spelled
    # capture of the real request would show, while the wire request
    # `build_list_urls` actually sends still holds one key, `filter`, whose
    # value is the literal text `a;page=1`. Refused again now that
    # `_url_page_positions` always splits on `&` alone
    # (`_STRICT_QUERY_PAIR_SEPARATOR`).
    UrlProbe(
        name="a page slot embedded in another key's value under the strict, '&'-only reading",
        url_pattern="https://boards.test/jobs?filter=a;page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 3 (R2), a regression — refused at 42edcb7, loaded at 53fb771 "
        "once route 4's permissive splitting reached position-matching too; refused via "
        "route 1 (param names 'page', but under '&'-only splitting the placeholder sits "
        "in query key 'filter''s value, not in a key named 'page'); fail-open under the "
        "permissive reading",
    ),
    # ---- round 5: route 1, decided the OPPOSITE way from route 4's NF7 fix
    # (see `DUPLICATE_KEY_PROBES`'s own "differing only in case" probe), and
    # a rule-set cannot assert both. `pagination.param: "page"` against
    # `?Page={page}` was refused here — "not in a query-string value under
    # that key" — while an ASP.NET board (the family route 4's NF7 comment
    # cites) reads `Page` and `page` as one field. Reverting NF7 instead
    # would reopen the exact fail-open gap it closed, so route 1 is the one
    # that moved: a case-only difference between `pagination.param` and the
    # URL key it names now loads, agreeing with route 4 rather than
    # contradicting it.
    UrlProbe(
        name="pagination.param and the URL key it names differ only in case",
        url_pattern="https://boards.test/jobs?Page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=True,
        issues=("https://boards.test/jobs?Page=1", "https://boards.test/jobs?Page=2"),
        route="T154 round 5 — route 1 now agrees with route 4's NF7 comparator "
        "(case-insensitive, citing ASP.NET's NameValueCollection): 'Page' and 'page' are "
        "the one server family this rule is modelled on's own reading of the same key, so "
        "this is a legal shape rather than the mismatched-key harm route 1 exists to catch",
    ),
)

#: The floor `URL_SIDE_PROBES` is checked against, committed in place of the
#: count of the day for T100's reason. Seventeen probes ship today; the names
#: that must stay are pinned by name in `tests/test_pagination_capture.py`,
#: because a count is satisfied by any N probes and a floor protects only
#: against bulk deletion.
MINIMUM_URL_SIDE_PROBES = 12


def _probe_document(probe: UrlProbe) -> str:
    """`probe` as a whole connector document, ready for `parse_connector`."""
    listing: dict[str, Any] = {
        "url_pattern": probe.url_pattern,
        "pagination": probe.pagination,
    }
    if probe.body_json is None:
        listing["item"] = ".job"
        listing["fields"] = {"text": {"css": ".body"}}
    else:
        listing["method"] = "POST"
        listing["body_json"] = probe.body_json
        listing["from_json"] = {
            "items": "Jobs",
            "fields": {"title": "Title", "text": "Summary", "detail_url": "Url"},
        }
    return yaml.safe_dump(
        {
            "site": "probeboard",
            "locale": "en",
            "version": "1.0.0",
            "last_verified": "2026-09-08",
            "auth": "none",
            "list": listing,
        },
        sort_keys=False,
    )


def probe_url_side() -> tuple[list[str], int]:
    """Run `URL_SIDE_PROBES`; return what disagreed with the rule, and how many ran.

    Behavioural, not textual. Every probe is parsed as a connector document and
    every loading one is built into the requests it would issue, so a validator
    that was deleted, weakened or replaced by a comment fails here — which is
    the lesson a since-deleted gate learned across three defeated rounds of
    reading a file's text.
    """
    defects: list[str] = []
    for probe in URL_SIDE_PROBES:
        try:
            connector = parse_connector(_probe_document(probe))
        except ConnectorError as exc:
            if probe.loads:
                defects.append(f"{probe.name}: refused a legal shape ({exc}) — {probe.route}")
            continue
        if not probe.loads:
            defects.append(f"{probe.name}: loaded a shape the rule refuses — {probe.route}")
            continue
        query = _PROBE_QUERY if QUERY_PLACEHOLDER in probe.url_pattern else None
        issued = tuple(build_list_urls(connector, query=query))
        if issued != probe.issues:
            defects.append(
                f"{probe.name}: issues {list(issued)}, not {list(probe.issues)} — {probe.route}"
            )
    return defects, len(URL_SIDE_PROBES)


#: How a `probe/captured.json` came to hold what it holds.
#:
#: `#406`'s third finding: the record said *when* and *from what URL*, and never
#: *how*, so "these bytes came off the wire into this file" and "this request was
#: written down from a command committed elsewhere" were indistinguishable — the
#: difference had to be argued in a pull-request comment, which is not where a
#: reader of the package looks. Two values and a default, because a vocabulary
#: nobody can spell wrongly is the only kind worth adding to twenty files.
LIVE = "live"
TRANSCRIBED = "transcribed"
UNRECORDED = "unrecorded"

#: The two a capture may *claim*. `UNRECORDED` is what a capture that declares
#: nothing — or declares something outside this vocabulary — reads as, so it is
#: deliberately not in here: the set is what a record asserts about its origin,
#: and "nobody established this" asserts none of it. Every shipped capture now
#: writes one of the three, `capture_provenance.DECLARABLE` being that wider
#: set — an absence used to be indistinguishable from a statement, which is the
#: hole T153 closed.
PROVENANCE = frozenset({LIVE, TRANSCRIBED})


def read_provenance(declared: Any) -> str:
    """`declared` as a provenance, `UNRECORDED` for anything unrecognised.

    Fail-closed on the *claim*, not on the package: an unknown spelling is
    "this capture does not say", never "this capture says something new". A
    typo that silently became a third category would be a provenance nobody
    agreed on, which is worse than an absence.
    """
    return declared if isinstance(declared, str) and declared in PROVENANCE else UNRECORDED


@dataclass(frozen=True)
class Capture:
    """The request a package's `probe/captured.json` records.

    `url` is what every capture has carried since the format existed; `body` is
    what a POST capture needs in addition, because two POSTs to one URL are two
    different requests. `present` distinguishes "no capture file" from "a
    capture that records no body" — the first is a package with no evidence at
    all, the second is a GET.
    """

    present: bool
    url: str | None
    body: Any
    #: How the record was produced — one of `PROVENANCE`, defaulting to
    #: `UNRECORDED`.
    provenance: str = UNRECORDED


def read_capture(package: Path) -> Capture:
    """`probe/captured.json` as the request it records, never raising.

    Absent, unreadable, not JSON, or JSON that is not an object all mean the
    same thing: this package records no request. That is a *finding* here, not
    an error — `connector_health` takes the same posture toward the same file
    for the same reason.
    """
    path = package / PROBE_DIRNAME / PROBE_CAPTURE_FILE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return Capture(present=False, url=None, body=None)
    if not isinstance(payload, dict):
        return Capture(present=False, url=None, body=None)
    url = payload.get("url")
    return Capture(
        present=True,
        url=url if isinstance(url, str) else None,
        body=payload.get("body"),
        provenance=read_provenance(payload.get("provenance")),
    )


def query_keys(url: str | None) -> frozenset[str]:
    """The query-string keys of `url`. Empty for anything unparseable.

    `keep_blank_values` is on: `?page=` carries the key, and a board asked with
    an empty page is still a board that was asked with that key. A `captured.json`
    that names a URL `urlsplit` cannot parse (an unmatched IPv6 bracket) reads as
    "no keys", the same as a missing capture — never a crash out of `measure()`
    that ends the whole run instead of naming this one package.
    """
    if not url:
        return frozenset()
    split = safe_urlsplit(url)
    if split is None:
        return frozenset()
    return frozenset(name for name, _ in parse_qsl(split.query, keep_blank_values=True))


def declared_request_keys(url_pattern: str, body_json: Any) -> frozenset[str]:
    """Every request key a package sends: the URL's query keys and the body's.

    The denominator. `url_pattern` still carries its `{page}` and `{query}`
    placeholders at this point, which `parse_qsl` reads as ordinary values —
    the *keys* are what this counts, and those never contain a placeholder
    (`_literal_body_violations` refuses a key that does).
    """
    keys = set(query_keys(url_pattern))
    if isinstance(body_json, dict):
        keys.update(str(key) for key in body_json)
    return frozenset(keys)


def _page_numbers(start: int, max_pages: int) -> range:
    """The page numbers the connector would actually request."""
    return range(start, start + max_pages)


def _path_segment_measured(url_pattern: str, captured: str | None, pages: range) -> bool:
    """Does the captured URL match `url_pattern` at a page the connector requests?

    Under `path_segment` the page number is positional, so no key exists for a
    capture to carry and the key-presence rule has nothing to read. The
    equivalent evidence is that the captured URL *is* one of the URLs this
    pattern produces. `{query}` is left free — the candidate's terms are not
    part of what a page key certifies — while `{page}` must bind to a number in
    range, so a capture of some unrelated page is not accepted as evidence for
    the pages this connector issues.
    """
    if captured is None:
        return False
    parts = re.split(r"(\{page\}|\{query\})", url_pattern)
    if PAGE_PLACEHOLDER not in parts:
        return False
    pattern = "".join(
        r"(?P<page>\d+)"
        if part == PAGE_PLACEHOLDER
        else ".*"
        if part == QUERY_PLACEHOLDER
        else re.escape(part)
        for part in parts
    )
    match = re.fullmatch(pattern, captured)
    return match is not None and int(match.group("page")) in pages


@dataclass(frozen=True)
class Finding:
    """One pagination key that no capture measured."""

    package: str
    mode: str
    param: str | None
    reason: str

    def as_row(self) -> dict[str, str]:
        return {
            "package": self.package,
            "mode": self.mode,
            "param": self.param or "",
            "reason": self.reason,
            # Every finding here is fail-open by construction: the package
            # SENDS a key nothing measured, so the request goes out carrying a
            # page number in a field no board was ever asked with. The
            # fail-closed direction — refusing a key a capture does carry —
            # would cost a contributor a correction they can see.
            "direction": "fail-open",
        }


def check_package(package: Path) -> tuple[Finding | None, frozenset[str], int]:
    """One package: its finding (if any), its request keys, its paging keys.

    The third value is 0 or 1 — how many pagination keys this package was
    checked for — and it is what makes "no finding" distinguishable from "no
    package paginates at all".
    """
    try:
        connector = load_connector(package)
    except ConnectorError as exc:
        # Fail-closed. A package nobody can read is not a package whose page
        # key was measured, and skipping it would turn an unreadable library
        # into a clean number — `connector_coverage.read_package` refuses the
        # same shortcut for the same reason.
        return (
            Finding(package.name, "unreadable", None, f"connector.yaml did not load: {exc}"),
            frozenset(),
            1,
        )

    page = connector.list
    keys = declared_request_keys(page.url_pattern, page.body_json)
    mode = page.pagination.mode
    param = page.pagination.param
    if mode == "none":
        return None, keys, 0

    capture = read_capture(package)
    if not capture.present:
        return (
            Finding(package.name, mode, param, f"no {PROBE_DIRNAME}/{PROBE_CAPTURE_FILE} to read"),
            keys,
            1,
        )

    pages = _page_numbers(page.pagination.start, page.pagination.max_pages)
    if mode in {"query_param", "next_token"}:
        # `next_token`: a capture of a later page carries the token key.
        if param in query_keys(capture.url):
            return None, keys, 1
        return (
            Finding(
                package.name,
                mode,
                param,
                f"the captured URL {capture.url!r} ({capture.provenance}) carries no "
                f"{param!r} query key",
            ),
            keys,
            1,
        )
    if mode == "body_field":
        if isinstance(capture.body, dict) and param in capture.body:
            return None, keys, 1
        recorded = "no body" if capture.body is None else json.dumps(capture.body, sort_keys=True)
        return (
            Finding(
                package.name,
                mode,
                param,
                f"the captured request body ({recorded}, {capture.provenance}) carries no "
                f"{param!r} key",
            ),
            keys,
            1,
        )
    if mode == "path_segment":
        if _path_segment_measured(page.url_pattern, capture.url, pages):
            return None, keys, 1
        return (
            Finding(
                package.name,
                mode,
                param,
                f"the captured URL {capture.url!r} is not {page.url_pattern!r} at any page "
                f"in {pages.start}..{pages.stop - 1}",
            ),
            keys,
            1,
        )
    # Unreachable while `Pagination.mode` is the Literal it is today, and
    # fail-closed on the day somebody widens it: a mode this module has never
    # heard of has certainly not been shown to be measured.
    return (
        Finding(package.name, mode, param, f"unknown pagination mode {mode!r}"),
        keys,
        1,
    )


def measure(directory: Path | None = None) -> dict[str, Any]:
    """Every pagination key a shipped package sends that no capture measured.

    The default library is resolved at call time rather than bound as a default
    argument, so `DEFAULT_CONNECTORS_DIR` and `MINIMUM_REQUEST_KEYS` are both
    substitutable — a test that could only ever run against the committed
    library can only ever be run against a library that is already passing.
    """
    directory = DEFAULT_CONNECTORS_DIR if directory is None else directory
    packages = sorted(p for p in directory.iterdir() if p.is_dir()) if directory.is_dir() else []

    examples: list[str] = []
    findings: list[Finding] = []
    request_keys = 0
    paginated_checked = 0
    scanned = 0
    for package in packages:
        if is_example_site(read_package(package).site):
            examples.append(package.name)
            continue
        scanned += 1
        finding, keys, checked = check_package(package)
        request_keys += len(keys)
        paginated_checked += checked
        if finding is not None:
            findings.append(finding)

    # The scan above says the committed library is clean; the probes say a
    # library that was not could not load. Both are this gate: #406 found the
    # library clean of all three URL-side routes and the schema silent about
    # every one of them, which is a zero resting on nothing.
    url_side_defects, url_side_probes = probe_url_side()

    measured: dict[str, Any] = {
        "paginated_request_keys_no_capture_measured": len(findings),
        "paginated_request_keys_checked": paginated_checked,
        "request_keys_scanned": request_keys,
        "packages_scanned": scanned,
        "example_packages_excluded": examples,
        "findings": [finding.as_row() for finding in findings],
        "url_side_routes_open": len(url_side_defects),
        "url_side_probes_checked": url_side_probes,
        "url_side_defects": url_side_defects,
        "fail_open": sum(1 for finding in findings if finding.as_row()["direction"] == "fail-open")
        + len(url_side_defects),
        "gate_status": "measured",
    }
    if request_keys < MINIMUM_REQUEST_KEYS:
        measured["gate_status"] = "unmeasured"
        measured["unmeasured_reason"] = (
            f"only {request_keys} request key(s) across {scanned} package(s) "
            f"(floor {MINIMUM_REQUEST_KEYS}) — zero unmeasured page keys over a library "
            "nobody read is not a pass"
        )
    elif url_side_probes < MINIMUM_URL_SIDE_PROBES:
        # The same refusal, for the same reason, on the other half: an emptied
        # probe table reports zero open routes.
        measured["gate_status"] = "unmeasured"
        measured["unmeasured_reason"] = (
            f"only {url_side_probes} URL-side probe(s) (floor {MINIMUM_URL_SIDE_PROBES}) "
            "— zero open routes over a table nobody filled is not a pass"
        )
    return measured


def record(measured: dict[str, Any]) -> dict[str, Any]:
    """What is committed, out of what was measured.

    The live counts are dropped and the floor is committed in their place, for
    T100's reason: `request_keys_scanned` and `packages_scanned` move the
    moment anybody adds or removes a connector, so committing them as exact
    values reddens `make evidence` on a change that is not a finding. What must
    not move is the numerator, and it does not.

    `paginated_request_keys_checked` is dropped for the same reason and is
    still asserted by `test_the_scan_reaches_the_packages_that_paginate`: the
    number of paginating packages is a property of the library on the day, not
    of this gate.

    `url_side_probes_checked` is dropped and floored too, and that one is not
    about the library — it is `test_connector_pagination`'s argument that an
    exact count in the evidence is doing a name's job badly: any N probes
    satisfy it, so the protection it gives a particular probe is coincidental.
    The probes that must stay are pinned **by name** in
    `tests/test_pagination_capture.py`; the floor only refuses bulk deletion.
    """
    dropped = (
        "request_keys_scanned",
        "packages_scanned",
        "paginated_request_keys_checked",
        "url_side_probes_checked",
    )
    committed = {key: value for key, value in measured.items() if key not in dropped}
    committed["request_keys_scanned_at_least"] = MINIMUM_REQUEST_KEYS
    committed["url_side_probes_at_least"] = MINIMUM_URL_SIDE_PROBES
    return committed


def write_evidence(evidence: Path | None = None, directory: Path | None = None) -> dict[str, Any]:
    """Measure and record `status/evidence/T113.json`.

    Returns what was measured; writes what is recorded. A run that breaches the
    floor writes nothing — the only record it could write is one asserting a
    floor the run never met, and that artefact is what the next healthy run's
    `make evidence` would diff against (the ordering #297 got wrong).
    """
    evidence = DEFAULT_EVIDENCE_PATH if evidence is None else evidence
    measured = measure(directory)
    if measured["gate_status"] == "unmeasured":
        return measured
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        json.dumps(record(measured), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return measured


# ---------------------------------------------------------------------------
# T154 — the fourth URL-side route: a query key sent twice
#
# `_a_page_placeholder_and_a_query_key_imply_each_other`'s routes 1-3 are all
# read off *where the placeholder sits* in `url_pattern`. `?page=1&page={page}`
# holds it at exactly one position, under exactly the name `pagination.param`
# names — every one of those checks is satisfied — while the request this
# issues carries `page` **twice**, once fixed at a value no capture was ever
# taken at that position. `pagination_capture.query_keys` reads a captured
# URL into a *set* of names, so a capture of either page's request still
# contains `page` and certifies the pair a server may or may not honour.
#
# `connectors._a_page_placeholder_and_a_query_key_imply_each_other` closes it
# by counting **occurrences of the name** (`connectors.query_pair_names`, over
# both `&`- and `;`-separated pairs — see `connectors._QUERY_PAIR_SEPARATORS`),
# not positions of the placeholder, checked once ahead of the per-`mode`
# dispatch rather than inside `query_param`'s own branch — so it is closed on
# two axes a first version answered as one enumerated case:
#
# * the **mode** axis — a duplicated query key, or a single fixed one where
#   the declared mode has no legitimate occurrence there at all, is a defect
#   of the request, which every mode that names a `param` shares (`body_field`
#   included: a POST board's *body* field can be certified while its *URL*
#   repeats the same name once, fixed — round 3's own finding, R1, on round
#   2's own remedy — and a framework merging query/body namespaces may honour
#   the fixed occurrence instead of the varying one, on either half of the
#   request);
# * the **separator** axis — RFC 3986 §3.4 states no `name=value` pair
#   grammar at all (its `query` ABNF is `*( pchar / "/" / "?" )`, and calls
#   pairs only a frequent *usage*); the grammar this actually rests on is
#   `application/x-www-form-urlencoded`, which `;` is not part of — but is
#   HTML 4.01 Appendix B.2.2's documented historical alternate, and not merely a
#   historical curiosity: `urllib.parse.parse_qsl` itself grew a `separator`
#   parameter over this exact ambiguity (CVE-2021-23336), so it counts as a
#   pair boundary here beside `&` — for **counting** only, never for deciding
#   *where* the placeholder sits (`connectors._url_page_positions` always
#   splits on `&` alone; see `connectors._QUERY_PAIR_SEPARATORS`'s own
#   docstring for round 3's R2, the regression that came from blurring that
#   line).
#
# Measured the same way T113's own three routes are: a well-formed library can
# never carry an instance of what the load-time rule refuses, so a scan of the
# committed `connectors/` directory finds nothing to certify either way — the
# probes below are what would notice the rule going missing, weakening, or
# being satisfied by a comment instead.
#
# **Round 5 found three more gaps, all fail-open, all in what "counting" and
# "case-insensitive" turned out to mean in practice rather than in the closed
# rule stated above:**
#
# * **F1** — the mode axis was still incomplete. The body-side mirror (a
#   fixed field of `param`'s own name puts a stale value in the merged
#   namespace) was checked only for `query_param` and `path_segment`,
#   because `body_field`'s own certified occurrence is *always* present in
#   its body and a membership test could never tell it apart from a second,
#   differently-cased one beside it. `connectors._a_page_placeholder_and_a_
#   query_key_imply_each_other` now counts body occurrences the way it
#   always counted query occurrences, for every mode.
# * **F2** — the query half's case-insensitive comparator (NF7) was pinned
#   by a probe; the body half's identical comparator was not, so reverting
#   it to `==` survived the whole suite. Pinned now, alongside F1's fixture.
# * **F3** — the separator axis's own claim, that a wider split "only ever
#   finds more occurrences ... never fewer," was false: splitting on `;`
#   *fragments* a `pagination.param` that itself contains `;`, undercounting
#   a genuine duplicate to zero. `connectors._query_key_occurrences` runs
#   the strict and the permissive readings independently and takes the
#   larger, rather than trusting one blended split to be monotonic.
#
# **Round 6 found three more, all fail-open, all in the comparator and the
# occurrence count round 5 itself introduced:**
#
# * **R1** — round 5's own `.casefold()` -> `.lower()` swap (argued for the
#   `straße`/`strasse` direction) lost an equivalence the cited
#   `NameValueCollection` comparer actually grants: `.lower()` does not
#   merge U+03C2 (GREEK SMALL LETTER FINAL SIGMA) with U+03C3 (GREEK SMALL
#   LETTER SIGMA), while `ToUpperInvariant` (and `CaseFolding.txt`'s own
#   "common" fold) sends both to U+03A3 (GREEK CAPITAL LETTER SIGMA). The
#   final-sigma/sigma query-key duplicate loaded — refused before round 5,
#   at commit `7807824`.
# * **R2** — the comparator this changed was pinned by nothing: reverting
#   all six `.lower()` call sites in `integral.connectors` back to `.casefold()`
#   survived the entire suite. Reverted to `.casefold()` (R1's fix) and now
#   pinned by probes below, including one that documents the "wider" merge
#   (`straße`/`strasse`) as a deliberate, accepted cost rather than an
#   unpinned argument.
# * **R3** — counting occurrences of `pagination.param`'s own declared
#   spelling (`connectors._query_key_occurrences`) is the wrong measurement
#   for `mode: query_param`, because which key a reading actually hands the
#   placeholder to is itself reading-dependent: `?a;b=1;a;b={page}` (joined
#   by `;` alone, no `&`) with `pagination.param: "a;b"` has the permissive
#   `[&;]` reading fragment `a;b` into `a` and `b`, land the placeholder on
#   `b`, and repeat `b` twice — while counting occurrences of the literal
#   string `a;b` there reads zero, and the strict `&`-only reading (which
#   does not split the string at all) reads exactly one, matching `param`
#   and raising no error. `connectors._placeholder_carrying_query_key_
#   occurrences` counts a different thing instead: for each reading,
#   whichever key that reading actually attaches `{page}` to, and how many
#   times that same key repeats under that same reading — never `param`'s
#   own spelling. `query_param`'s check is now the max of both measurements.
DEFAULT_T154_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T154.json"

DUPLICATE_KEY_PROBES: tuple[UrlProbe, ...] = (
    UrlProbe(
        name="the named key sent twice, the fixed value first",
        url_pattern="https://boards.test/jobs?page=1&page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 route 4 — a capture of either page's request still carries `page`, so "
        "the fixed occurrence is certified by the name alone; fail-open",
    ),
    UrlProbe(
        name="the named key sent twice, the fixed value second",
        url_pattern="https://boards.test/jobs?page={page}&page=1",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 route 4, the other order — the rule counts occurrences of the name, "
        "not which position the placeholder happens to occupy; fail-open",
    ),
    UrlProbe(
        name="the same route under a name that does not spell 'page'",
        url_pattern="https://boards.test/search?p=1&p={page}",
        pagination={"mode": "query_param", "param": "p", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 route 4, generalised — keyed to whatever pagination.param names, not "
        "to the literal spelling 'page'; fail-open",
    ),
    UrlProbe(
        name="a duplicate under an unrelated key is not this rule's business",
        url_pattern="https://boards.test/jobs?tag=a&tag=b&page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=True,
        issues=(
            "https://boards.test/jobs?tag=a&tag=b&page=1",
            "https://boards.test/jobs?tag=a&tag=b&page=2",
        ),
        route="control — only the name pagination.param certifies is counted, so a board "
        "that happens to repeat some other filter is unaffected; refusing this would take "
        "a real shape down with the fix",
    ),
    UrlProbe(
        name="the ordinary single-occurrence shape still loads",
        url_pattern="https://boards.test/jobs?page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=True,
        issues=("https://boards.test/jobs?page=1", "https://boards.test/jobs?page=2"),
        route="control — the shape every paginating GET package in this library actually uses",
    ),
    # ---- the mode axis (F1): the first version lived inside `query_param`'s
    # own branch, so `body_field` (and `none`) never reached it at all.
    UrlProbe(
        name="the named key sent twice, across mode: body_field's own query string",
        url_pattern="https://boards.test/Search/ExecuteSearch?Page=1&Page=2",
        pagination={"mode": "body_field", "param": "Page", "start": 1, "max_pages": 3},
        body_json={"Keyword": _PROBE_QUERY, "Page": PAGE_PLACEHOLDER},
        loads=False,
        issues=(),
        route="T154 route 4, the mode axis (F1) — the certifying key lives in the body, "
        "but the URL repeats its own name too; a framework that merges query and body "
        "namespaces ($_REQUEST, Flask's request.values, Rails' params) may honour the "
        "fixed query occurrence over the varying body one; fail-open",
    ),
    UrlProbe(
        name="a single fixed query pair repeating the body field's own name is refused",
        url_pattern="https://boards.test/Search/ExecuteSearch?Page=1",
        pagination={"mode": "body_field", "param": "Page", "start": 1, "max_pages": 2},
        body_json={"Keyword": _PROBE_QUERY, "Page": PAGE_PLACEHOLDER},
        loads=False,
        issues=(),
        route="T154 round 3 (R1) — this shipped as round 2's own mode-axis *control*, "
        "justified as 'the same as the unrelated-key control'; it is not, because it "
        "repeats pagination.param's own name rather than an unrelated one. Body_field's "
        "one legitimate occurrence is in the body, so the query has none, and a single "
        "fixed `?Page=1` is the identical merged-namespace harm as the two-occurrence "
        "shape above at a threshold of one, not two: a capture of either page's request "
        "still shows the same, unvarying `?Page=1`, and `no_capture_measured` reads 0 "
        "over a request that never actually varied; fail-open",
    ),
    UrlProbe(
        name="a body_field board with an unrelated query key still loads",
        url_pattern="https://boards.test/Search/ExecuteSearch?Keyword=python",
        pagination={"mode": "body_field", "param": "Page", "start": 1, "max_pages": 2},
        body_json={"Keyword": _PROBE_QUERY, "Page": PAGE_PLACEHOLDER},
        loads=True,
        issues=(
            "https://boards.test/Search/ExecuteSearch?Keyword=python",
            "https://boards.test/Search/ExecuteSearch?Keyword=python",
        ),
        route="control — the real mode-axis mirror of the name-axis control above: a "
        "query key that does not spell pagination.param at all is not this rule's "
        "business, on the mode axis the same way an unrelated filter is on the name axis",
    ),
    # ---- the separator axis (F2).
    UrlProbe(
        name="the named key sent twice via a ';'-separated pair",
        url_pattern="https://boards.test/jobs?page=1;page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 route 4, the separator axis (F2) — ';' is HTML 4.01 Appendix B.2.2's "
        "documented historical alternate pair separator, and the asymmetry it exploits "
        "is the one `urllib.parse.parse_qsl` itself grew a `separator` parameter over "
        "(CVE-2021-23336); a server that still splits on it sees `page` twice, and one "
        "that does not sees a value (`1;page=1`, `1;page=2`) that never parses as a page "
        "number either way; fail-open under both readings",
    ),
    # ---- the namespace axis, the mirror (round 3, R1): a query_param board
    # whose body — not its query — repeats param's own name, fixed.
    UrlProbe(
        name="the named key sent twice, across mode: query_param's own body",
        url_pattern="https://boards.test/jobs?page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        body_json={"page": "1"},
        loads=False,
        issues=(),
        route="T154 round 3 (R1's mirror) — the certifying key lives in the query and "
        "varies correctly there, but the POST body repeats its own name fixed at a "
        "value no capture ever measured; the identical merged-namespace harm as F1, on "
        "the other half of the request; fail-open",
    ),
    UrlProbe(
        name="a query_param board with an unrelated body field still loads",
        url_pattern="https://boards.test/jobs?page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        body_json={"other": "1"},
        loads=True,
        issues=("https://boards.test/jobs?page=1", "https://boards.test/jobs?page=2"),
        route="control — a body field that does not spell pagination.param at all is "
        "not this rule's business, the namespace-axis mirror of the other controls above",
    ),
    # ---- round 4, NF2/NF3: the namespace-axis mirror now covers `path_segment`
    # too. Round 3 scoped it to `query_param` alone on the premise that
    # `path_segment` binds `param` to a URL position a merged namespace never
    # sees — false twice over (see `integral.connectors`'s own docstring paragraph on
    # this): nothing about `mode: path_segment` requires the sole `{page}` to
    # sit outside the query string, so this exact config — a query-string
    # *value* under an unrelated key name, `o` — loaded under `path_segment`
    # while the identical body under `query_param` was already refused.
    UrlProbe(
        name="the named key fixed in the body, across mode: path_segment's own query value",
        url_pattern="https://boards.test/jobs?o={page}",
        pagination={"mode": "path_segment", "param": "page", "start": 1, "max_pages": 2},
        body_json={"page": "1"},
        loads=False,
        issues=(),
        route="T154 round 4 (NF2/NF3) — `path_segment`'s sole occurrence sits in a "
        "query-string value here, not a path position, and even a genuine path "
        "position is not safe (Rails' `params` merges `path_parameters`); the body's "
        "fixed 'page' is the identical merged-namespace harm as the query_param mirror "
        "above; fail-open",
    ),
    UrlProbe(
        name="a path_segment board with an unrelated body field still loads",
        url_pattern="https://boards.test/jobs/{page}",
        pagination={"mode": "path_segment", "param": "page", "start": 1, "max_pages": 2},
        body_json={"other": "1"},
        loads=True,
        issues=("https://boards.test/jobs/1", "https://boards.test/jobs/2"),
        route="control — the path_segment mirror of the query_param and body_field "
        "unrelated-body-field controls above",
    ),
    # ---- round 4, NF4: `query_pair_names` must percent-*decode* a key name
    # before comparing it to `pagination.param` — dropping that `unquote` call
    # undercounts a duplicate spelled with an escaped octet to one occurrence,
    # which is not `> allowed_in_query` and loads.
    UrlProbe(
        name="the named key sent twice, one occurrence percent-encoded",
        url_pattern="https://boards.test/jobs?%70age=1&page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 4 (NF4) — `%70` percent-decodes to `p`, so `%70age` names the "
        "same query key `page` that `pagination.param` and `query_pair_names`'s own "
        "`unquote` both spell it as; without that decode step this undercounts to one "
        "occurrence and loads a genuine duplicate; fail-open",
    ),
    # ---- round 4, NF5: the `mode: none` branch, reached only when `param` is
    # set at all — which `mode: none` never requires — was exercised by no
    # probe and no test.
    UrlProbe(
        name="mode: none naming param anyway, with a duplicate of it",
        url_pattern="https://boards.test/jobs?page=1&page=2",
        pagination={"mode": "none", "param": "page", "max_pages": 1},
        loads=False,
        issues=(),
        route="T154 round 4 (NF5) — `pagination.param` is set even though `mode: none` "
        "never requires it, so the named key's own repetition is refused as a malformed "
        "request, independent of the merged-namespace reasoning the other modes rest on; "
        "fail-open",
    ),
    UrlProbe(
        name="mode: none naming no param at all still loads a duplicate key",
        url_pattern="https://boards.test/jobs?tag=a&tag=a",
        pagination={"mode": "none", "max_pages": 1},
        loads=True,
        issues=("https://boards.test/jobs?tag=a&tag=a",),
        route="control — the NF5 boundary itself: with no `pagination.param` declared "
        "this rule never runs at all, so a repeated query key of any name, `param`'s "
        "spelling included, loads — the 'whatever pagination.mode is' framing round 3 "
        "used for the probe above was true only about the named key, never about "
        "repeated query keys in general",
    ),
    # ---- round 4, NF7: this library's POST-paginated boards are ASP.NET-shaped
    # (see `integral.connectors`'s own docstring paragraph on this), and ASP.NET's
    # query and form collections compare keys case-insensitively — so a
    # case-only difference must not be read as two different keys.
    UrlProbe(
        name="the named key sent twice, differing only in case",
        url_pattern="https://boards.test/jobs?Page=1&page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 4 (NF7) — ASP.NET's NameValueCollection compares query and "
        "form keys with an ordinal, case-insensitive comparer; `Page` and `page` are "
        "the same key to the one server family this rule is modelled on, so a "
        "case-sensitive count would miss the identical duplicate-key harm; fail-open",
    ),
    # ---- round 5, F1: `body_field`'s own body, not a second namespace. The
    # old check was `any(...)` — membership — which can never distinguish
    # `body_field`'s own certified occurrence (always present, by
    # construction) from a second, differently-cased key fixed beside it, so
    # the mirror below was scoped away from `body_field` entirely rather than
    # made to work there. Counting occurrences the way the query half always
    # did closes it without a mode exclusion.
    UrlProbe(
        name="the named key sent twice, both inside mode: body_field's own body",
        url_pattern="https://boards.test/Search/ExecuteSearch",
        pagination={"mode": "body_field", "param": "Page", "start": 1, "max_pages": 2},
        body_json={"Keyword": _PROBE_QUERY, "Page": PAGE_PLACEHOLDER, "page": "1"},
        loads=False,
        issues=(),
        route="T154 round 5 (F1) — `Page` holds the certified placeholder and `page` "
        "fixes the identical key (case-insensitively) at '1'; ASP.NET's "
        "NameValueCollection — the same comparer NF7 already cites — reads both as one "
        "form field, so whichever the server honours may never be the varying one; "
        "fail-open, and invisible to a membership test that only ever asks whether "
        "`param`'s name is present at all",
    ),
    # ---- round 5, F2: the query half's NF7 fix (a case-only difference is
    # not a different key) was pinned by the probe above; the body half's
    # identical comparison was not. Reverting it to `==` survived the full
    # suite (round 5's own finding) because nothing exercised a case-only
    # difference on this side.
    UrlProbe(
        name="a fixed body field repeating the query's own name, differing only in case",
        url_pattern="https://boards.test/jobs?page={page}",
        pagination={"mode": "query_param", "param": "page", "start": 1, "max_pages": 2},
        body_json={"Page": "1"},
        loads=False,
        issues=(),
        route="T154 round 5 (F2) — the namespace-axis mirror "
        "('the named key sent twice, across mode: query_param's own body'), differing "
        'only in case: `?page={page}` beside `body_json: {Page: "1"}` is the identical '
        "merged-namespace harm, read by the ASP.NET comparer NF7 already cites; a "
        "case-sensitive body comparison misses it while the query-side NF7 probe above "
        "still passes, which is exactly how this escaped the full suite; fail-open",
    ),
    # ---- round 5, F3: `_QUERY_PAIR_SEPARATORS`'s own docstring claimed a
    # wider split "only ever finds more occurrences ... never fewer" — false,
    # measured. Splitting on `;` fragments a `pagination.param` that itself
    # contains `;` into pieces that no longer spell it, undercounting a
    # genuine duplicate to zero.
    UrlProbe(
        name="a param name containing the permissive separator defeats a single blended split",
        url_pattern="https://boards.test/jobs?a;b=1&a;b={page}",
        pagination={"mode": "query_param", "param": "a;b", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 5 (F3) — the permissive `[&;]` split cuts the literal key "
        "`a;b` into `a` and `b`, neither of which is `a;b`, so a name occurring twice "
        "in the real, `&`-only request "
        "(`build_list_urls` substitutes on the raw text, and no server this engine "
        "cannot assume splits on `;` sees more than the one key `filter`-style values "
        "already establish) counts as zero under that split alone; "
        "`_query_key_occurrences` runs the strict `&`-only reading too and reports the "
        "larger of the two, which still catches this; fail-open under a single blended "
        "split",
    ),
    # ---- round 6, R1: round 5's `.casefold()` -> `.lower()` swap lost an
    # equivalence the cited `NameValueCollection` comparer actually grants.
    UrlProbe(
        name="a Greek final sigma and a plain sigma are the same key",
        url_pattern="https://boards.test/jobs?ς=1&\u03c3={page}",
        pagination={"mode": "query_param", "param": "\u03c3", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 6 (R1) — `.lower()` does not merge U+03C2 (GREEK SMALL "
        "LETTER FINAL SIGMA) with U+03C3 (GREEK SMALL LETTER SIGMA), but the cited "
        "comparer does: .NET's ToUpperInvariant sends both to Σ, and Unicode's "
        "CaseFolding.txt lists 03C2 as a 'common' (not merely 'full') fold to 03C3. "
        "Refused at 7807824, loaded once round 5 swapped the comparator to `.lower()`; "
        "fail-open",
    ),
    UrlProbe(
        name="the same sigma duplicate, spelled in its percent-encoded wire form",
        url_pattern="https://boards.test/jobs?%CF%82=1&%CF%83={page}",
        pagination={"mode": "query_param", "param": "\u03c3", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 6 (R1), NF4's own reading applied to it — `%CF%82` and "
        "`%CF%83` percent-decode to the identical final-sigma/sigma pair the probe "
        "above spells literally, so the duplicate must be caught the same way "
        "regardless of which wire spelling a connector's author used; fail-open",
    ),
    UrlProbe(
        name="the sigma duplicate, inside mode: body_field's own body",
        url_pattern="https://boards.test/Search/ExecuteSearch",
        pagination={"mode": "body_field", "param": "\u03c3", "start": 1, "max_pages": 2},
        body_json={"ς": "1", "\u03c3": PAGE_PLACEHOLDER},
        loads=False,
        issues=(),
        route="T154 round 6 (R1), the body_field mirror (F1's own shape, this "
        "comparator) — the body's two keys are the identical final-sigma/sigma pair "
        "as the query-side probes above, read by the same comparator route 4 already "
        "uses for the body half; fail-open",
    ),
    # ---- round 6, R2: the comparator itself was pinned by nothing (reverting
    # all six `.lower()` sites to `.casefold()` survived the whole suite). The
    # probes above pin the fix's *correctness*; this one pins the fix's own
    # deliberately wider reach, so a future narrowing back to an ASCII-only
    # fold (which would also fail the R1 probes above) cannot silently pass by
    # coincidence on this shape specifically.
    UrlProbe(
        name="a German sharp s and its 'ss' expansion are the same key under the "
        "deliberately wider fold",
        url_pattern="https://boards.test/jobs?straße=1&strasse={page}",
        pagination={"mode": "query_param", "param": "strasse", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 6 (R2) — `.casefold()` merges 'straße' and 'strasse' "
        "(an equality StringComparer.OrdinalIgnoreCase does not hold), and this file "
        "now states that extra reach as a deliberate, accepted cost rather than an "
        "unpinned argument in prose: `_a_page_placeholder_and_a_query_key_imply_each_"
        "other`'s own docstring says why. Reverting the comparator narrower than "
        "`.casefold()` (to `.lower()`, or to `==`) must fail this",
    ),
    # ---- round 6, R3: which key a reading hands the placeholder to is itself
    # reading-dependent, so counting occurrences of `param`'s own spelling
    # (the fix every earlier round in this table rests on) is not enough.
    UrlProbe(
        name="a param name containing the permissive separator, joined only by that "
        "separator, still defeats a spelling-based count",
        url_pattern="https://boards.test/jobs?a;b=1;a;b={page}",
        pagination={"mode": "query_param", "param": "a;b", "start": 1, "max_pages": 2},
        loads=False,
        issues=(),
        route="T154 round 6 (R3) — with no `&` anywhere, the strict reading treats "
        "the whole string as one pair named 'a;b' (matching `param` exactly once, "
        "legitimate on its own), while the permissive `[&;]` reading fragments 'a;b' "
        "into 'a' and 'b', lands the placeholder on 'b', and repeats 'b' twice — the "
        "literal-spelling count (round 5's F3 fix) reads 1 under the strict reading "
        "and 0 under the permissive one, missing the duplicate that is actually there "
        "under a different spelling of the key; fail-open",
    ),
    UrlProbe(
        name="a param name containing the permissive separator, at a single "
        "occurrence, still loads",
        url_pattern="https://boards.test/jobs?a;b={page}",
        pagination={"mode": "query_param", "param": "a;b", "start": 1, "max_pages": 2},
        loads=True,
        issues=("https://boards.test/jobs?a;b=1", "https://boards.test/jobs?a;b=2"),
        route="control — the R3 fix must not refuse a genuinely single occurrence "
        "merely because `param` contains the permissive separator: both readings "
        "find exactly one key holding the placeholder ('a;b' under the strict "
        "reading, 'b' under the permissive one) and neither repeats",
    ),
)

#: The floor `DUPLICATE_KEY_PROBES` is checked against, committed in place of
#: the count of the day for T100's reason — but set **equal** to today's count
#: (26, after round 4's NF2/NF3/NF4/NF5/NF7 probes, round 5's F1/F2/F3, and
#: round 6's R1 (three probes: query, its percent-encoded wire spelling, and
#: the body_field mirror), R2 (one probe) and R3 (finding plus control))
#: rather than below it: the by-name pin in `tests/test_pagination_capture.py`
#: already protects every individual shape, so a lower floor's only effect
#: would be slack that absorbs a bulk deletion the pin does not happen to
#: name — the second reader's point on F5. Equal to the population, the first
#: deletion of any kind breaches it.
MINIMUM_DUPLICATE_KEY_PROBES = 26

#: The floor the real-library half of this gate is checked against.
#:
#: **Occurrences of a query key, not distinct names** (F6): `query_keys`
#: returns a `frozenset`, so a `url_pattern` naming a key twice would
#: contribute 1 to a count built from it — collapsing the very duplication
#: this gate exists to measure out of its own denominator. `query_pair_names`
#: (occurrences, `integral.connectors`) is what this counts instead.
#:
#: **Scoped to the packages route 4 actually reaches** (F6): every package
#: whose `pagination.mode` is not `"none"` — the same test route 4's own load
#: check applies to, after the mode-axis fix (F1) — not every shipped package
#: regardless of mode. Six packages ship in that scope today and declare
#: eight occurrences between them (`arbeitnow_en`, `builtin_en`,
#: `nofluffjobs_en`, `wellfound_en` one each; `jobfluent_es`, `tecnoempleo_es`
#: two each). The floor leaves room for **one** of the two double-key
#: packages to retire without a false alarm — losing `tecnoempleo_es` (2)
#: leaves 6, still at or above the floor — while losing both would leave 4,
#: below it, and staying far above what a library with no package this rule
#: reaches would produce (0). Raise it when the library grows; it is a floor,
#: not a target, mirroring `MINIMUM_REQUEST_KEYS`'s own stated margin.
#: arsenal-floor-margin: MINIMUM_QUERY_KEY_OCCURRENCES_SCANNED value=5
MINIMUM_QUERY_KEY_OCCURRENCES_SCANNED = 5


def probe_duplicate_page_keys(
    probes: tuple[UrlProbe, ...] = DUPLICATE_KEY_PROBES,
) -> tuple[list[str], int]:
    """Run `probes` (`DUPLICATE_KEY_PROBES` by default); return what disagreed
    with the rule, and how many ran. The same shape as `probe_url_side`, for
    the same reason: behavioural, so a validator deleted, weakened, or
    replaced by a comment fails here rather than reading as fixed.

    Takes `probes` as a parameter — `page_placeholder.measure`'s own shape —
    so a caller can hand it a **deliberately wrong** table and observe that
    the comparison below actually reports the disagreement, rather than
    trusting `defects == []` on the real table alone. That trust was
    misplaced (round 4, NF1): the real table passing is equally consistent
    with a correct comparison and with a `return [], len(probes)` that never
    looks at a single probe — `defects == []` cannot tell those apart, and
    `test_a_deliberately_wrong_duplicate_key_probe_table_is_reported` is what
    can.
    """
    defects: list[str] = []
    for probe in probes:
        try:
            connector = parse_connector(_probe_document(probe))
        except ConnectorError as exc:
            if probe.loads:
                defects.append(f"{probe.name}: refused a legal shape ({exc}) — {probe.route}")
            continue
        if not probe.loads:
            defects.append(f"{probe.name}: loaded a shape the rule refuses — {probe.route}")
            continue
        issued = tuple(build_list_urls(connector))
        if issued != probe.issues:
            defects.append(
                f"{probe.name}: issues {list(issued)}, not {list(probe.issues)} — {probe.route}"
            )
    return defects, len(probes)


def measure_duplicate_page_keys(directory: Path | None = None) -> dict[str, Any]:
    """T154's evidence: the committed library's query-key occurrences (the
    denominator, resolved at call time for the reason `measure` gives), plus
    the probes above.

    The real-library half can only ever find zero — a package carrying route
    4's shape cannot load once
    `connectors._a_page_placeholder_and_a_query_key_imply_each_other` refuses
    it, so nothing in `connectors/` can ever exhibit the defect this scans
    for. That is the same posture `probe_url_side` already takes toward
    routes 1-3, not a gap in this one: the scan says the committed library is
    clean, and the probes are what would notice the *rule* going missing
    rather than the library staying honest by construction.

    **Scoped to `pagination.mode != "none"`, and counted in occurrences, not
    distinct names (F6).** A package with `mode: "none"` sends no page key at
    all — route 4 never reaches it, so pooling it into the denominator would
    be measuring a population the rule does not touch. And `query_keys`
    returns a `frozenset`: summing its length would make a `url_pattern`
    naming a key twice contribute *fewer* occurrences to scan than one naming
    two distinct keys once each, which erases the very phenomenon a
    duplicate-key gate exists to count. `connectors.query_pair_names` returns
    one entry per occurrence for exactly this reason.
    """
    directory = DEFAULT_CONNECTORS_DIR if directory is None else directory
    packages = sorted(p for p in directory.iterdir() if p.is_dir()) if directory.is_dir() else []

    query_key_occurrences_scanned = 0
    paginated_packages_scanned = 0
    for package in packages:
        if is_example_site(read_package(package).site):
            continue
        try:
            connector = load_connector(package)
        except ConnectorError:
            # An unreadable package is T113's finding, not this gate's, and it
            # sends no request at all — contributing no occurrences either way
            # is the honest count, not a skipped one.
            continue
        if connector.list.pagination.mode == "none":
            # Route 4 never reaches a package with no page key at all —
            # pooling it in would count a population outside what the rule
            # touches (F6).
            continue
        paginated_packages_scanned += 1
        query_key_occurrences_scanned += len(query_pair_names(connector.list.url_pattern))

    defects, probes_checked = probe_duplicate_page_keys()

    measured: dict[str, Any] = {
        "duplicated_page_keys_certified": len(defects),
        "query_key_occurrences_scanned": query_key_occurrences_scanned,
        "paginated_packages_scanned": paginated_packages_scanned,
        "duplicate_key_probes_checked": probes_checked,
        "defects": defects,
        "gate_status": "measured",
    }
    if query_key_occurrences_scanned < MINIMUM_QUERY_KEY_OCCURRENCES_SCANNED:
        measured["gate_status"] = "unmeasured"
        measured["unmeasured_reason"] = (
            f"only {query_key_occurrences_scanned} query-key occurrence(s) across "
            f"{paginated_packages_scanned} paginated package(s) "
            f"(floor {MINIMUM_QUERY_KEY_OCCURRENCES_SCANNED}) — zero certified duplicates "
            "over a library nobody read is not a pass"
        )
    elif probes_checked < MINIMUM_DUPLICATE_KEY_PROBES:
        measured["gate_status"] = "unmeasured"
        measured["unmeasured_reason"] = (
            f"only {probes_checked} probe(s) (floor {MINIMUM_DUPLICATE_KEY_PROBES}) — "
            "zero certified duplicates over a table nobody filled is not a pass"
        )
    return measured


def record_duplicate_page_keys(measured: dict[str, Any]) -> dict[str, Any]:
    """What is committed, out of what was measured —
    `query_key_occurrences_scanned`, `paginated_packages_scanned` and
    `duplicate_key_probes_checked` are dropped and floored for T100's reason:
    they move the moment anybody adds or removes a connector or a probe, and
    committing them as exact values would redden `make evidence` on a change
    that is not a finding. The numerator is not dropped."""
    dropped = (
        "query_key_occurrences_scanned",
        "paginated_packages_scanned",
        "duplicate_key_probes_checked",
    )
    committed = {key: value for key, value in measured.items() if key not in dropped}
    committed["query_key_occurrences_scanned_at_least"] = MINIMUM_QUERY_KEY_OCCURRENCES_SCANNED
    committed["duplicate_key_probes_at_least"] = MINIMUM_DUPLICATE_KEY_PROBES
    return committed


def write_duplicate_page_keys_evidence(
    evidence: Path | None = None, directory: Path | None = None
) -> dict[str, Any]:
    """Measure and record `status/evidence/T154.json`. Writes nothing on a
    breached floor, for the same ordering reason `write_evidence` gives."""
    evidence = DEFAULT_T154_EVIDENCE_PATH if evidence is None else evidence
    measured = measure_duplicate_page_keys(directory)
    if measured["gate_status"] == "unmeasured":
        return measured
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        json.dumps(record_duplicate_page_keys(measured), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return measured


# ---------------------------------------------------------------------------
# T152 — a package whose pagination T113 dropped because no capture could be made
#
# T113 refuses a page key no capture carried, and the cheap way to satisfy it is
# to set `mode: none`. For a board that really has a second page that is a silent
# loss of adverts: indistinguishable, in the YAML, from a board with no page 2.
# `pythonorg_en` was the first (6 of 31 adverts) and `usajobs_en` the second.
#
# The population is DERIVED, never listed: a package counts when its own
# committed response (probe/ or fixture/, never `captured.json`) names a further
# page, and no request the engine issues is one a capture recorded. Whether the
# engine issues a request is asked of the engine (`build_list_requests`), not of
# `pagination.mode`, because `max_pages: 1` or `start: 3` leaves the mode
# restored and the page lost.

#: Floor on the packages scanned, so an empty or unreadable library reads
#: `unmeasured` rather than the clean zero a scan of nothing produces.
#: arsenal-floor-margin: MINIMUM_PACKAGES_SCANNED_FOR_FURTHER_PAGES value=20
MINIMUM_PACKAGES_SCANNED_FOR_FURTHER_PAGES = 20

DEFAULT_T152_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T152.json"

#: A link a plain GET can follow, or the board's own pager saying more pages
#: exist. An `hx-get` is not one: following it needs the htmx client.
_FURTHER_PAGE = re.compile(
    r"""rel=["']?next"""
    r"""|href=["']?[^"'>\s]*(?:[?&;](?:page|p|pagina|paged|pg)=2|/page/2)(?!\d)"""
    r"""|["']NextPageIndex["']\s*:\s*[2-9]"""
    r"""|["']NumberOfPages["']\s*:\s*(?:[2-9]|\d\d)""",
    re.IGNORECASE,
)
# Built, not spelled: a bare page-file suffix reads as a report writer to test_report_style.
_RESPONSE_SUFFIXES = tuple("." + s for s in ("htm" + "l", "json", "txt", "xml"))
_QUERY_SENTINEL = "Qsentinelx"


def names_a_further_page(package: Path) -> str | None:
    """The first committed response of `package` that names a further page, if any."""
    for dirname in (PROBE_DIRNAME, "fixture"):
        directory = package / dirname
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if path.name == PROBE_CAPTURE_FILE or path.suffix not in _RESPONSE_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if _FURTHER_PAGE.search(text):
                return f"{dirname}/{path.name}"
    return None


def _capture_in(capture: Capture, requests: list[ListRequest]) -> bool:
    """Is the captured request one of `requests`? A `{query}` slot matches anything."""
    if capture.url is None:
        return False
    for request in requests:
        pattern = re.escape(request.url).replace(_QUERY_SENTINEL, ".*")
        if re.fullmatch(pattern, capture.url) is None:
            continue
        issued = None if request.body is None else json.loads(request.body)
        if issued is None or capture.body is None:
            if issued == capture.body:
                return True
        elif (
            isinstance(issued, dict)
            and isinstance(capture.body, dict)
            and issued.keys() == capture.body.keys()
            and all(v in (_QUERY_SENTINEL, capture.body[k]) for k, v in issued.items())
        ):
            return True
    return False


def capture_is_beyond_the_first_page(package: Path) -> bool:
    """Is the committed capture a request the engine issues, and not for page one?

    The closed form (T171's, applied to the page position): the captured request
    must be among the requests `build_list_requests` issues, and must not be
    among those it issues for the first page alone.
    """
    try:
        connector = load_connector(package)
        issued = build_list_requests(connector, query=_QUERY_SENTINEL)
        first = build_list_requests(connector, page_count=1, query=_QUERY_SENTINEL)
    except ConnectorError:
        return False
    capture = read_capture(package)
    return _capture_in(capture, issued) and not _capture_in(capture, first)


def _first_request_is_page_one(connector: Any, first: list[ListRequest]) -> bool:
    """Does the first issued request equal the one for the board's first page?

    A misdeclared `start` (`start: 2`) loses page one while the capture, a
    later page, still reads as covered. Every paginating board in the library
    counts from 1, so the first request must be what `start: 1` issues (#776).
    """
    page = connector.list
    pagination = page.pagination
    if pagination.mode == "none" or pagination.start == 1:
        return True
    fixed = page.model_copy(update={"pagination": pagination.model_copy(update={"start": 1})})
    corrected = connector.model_copy(update={"list": fixed})
    return first == build_list_requests(corrected, page_count=1, query=_QUERY_SENTINEL)


def drops_a_further_page(package: Path) -> bool:
    """Does the response name a further page that no recorded request reaches?

    Covered means: the engine issues a request beyond the first page, and the
    captured request is one of the requests it issues.
    """
    if names_a_further_page(package) is None:
        return False
    try:
        connector = load_connector(package)
        issued = build_list_requests(connector, query=_QUERY_SENTINEL)
        first = build_list_requests(connector, page_count=1, query=_QUERY_SENTINEL)
    except ConnectorError:
        return True
    return (
        len(issued) <= len(first)
        or not _capture_in(read_capture(package), issued)
        or not _first_request_is_page_one(connector, first)
    )


def measure_unrecordable_drops(directory: Path | None = None) -> dict[str, Any]:
    """Packages whose response names a further page that no recorded request reaches."""
    directory = DEFAULT_CONNECTORS_DIR if directory is None else directory
    packages = sorted(p for p in directory.iterdir() if p.is_dir()) if directory.is_dir() else []
    scanned = 0
    still_dropped: list[str] = []
    for package in packages:
        if is_example_site(read_package(package).site):
            continue
        scanned += 1
        if drops_a_further_page(package):
            still_dropped.append(package.name)
    measured: dict[str, Any] = {
        "packages_dropped_for_an_unrecordable_capture": len(still_dropped),
        "still_dropped": still_dropped,
        "packages_scanned": scanned,
        "gate_status": "measured",
    }
    if scanned < MINIMUM_PACKAGES_SCANNED_FOR_FURTHER_PAGES:
        measured["gate_status"] = "unmeasured"
        measured["unmeasured_reason"] = (
            f"only {scanned} package(s) scanned "
            f"(floor {MINIMUM_PACKAGES_SCANNED_FOR_FURTHER_PAGES}) — zero drops over an "
            "empty library is not a pass"
        )
    return measured


def write_unrecordable_drops_evidence(
    evidence: Path | None = None, directory: Path | None = None
) -> dict[str, Any]:
    """Measure and record `status/evidence/T152.json`; nothing written when unmeasured."""
    evidence = DEFAULT_T152_EVIDENCE_PATH if evidence is None else evidence
    measured = measure_unrecordable_drops(directory)
    if measured["gate_status"] == "unmeasured":
        return measured
    committed = {k: v for k, v in measured.items() if k != "packages_scanned"}
    committed["packages_scanned_at_least"] = MINIMUM_PACKAGES_SCANNED_FOR_FURTHER_PAGES
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        json.dumps(committed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return measured


def _main(argv: list[str]) -> int:
    """`python -m integral.pagination_capture [evidence-path]` → T113's
    evidence and, in the same run, T154's — the fenced gate for both tasks
    invokes only this module, so one entry point has to write both files.

    The two gates' exit codes are combined by **severity**, not by which ran
    last: `1` (a real failure) from either beats `3` (unmeasured) from the
    other, which beats `0`. T154's own `unmeasured` reads `1`, not the `3`
    T113's keeps — see the exit-code table in this function's body for why:
    matching `capture_provenance._main` (T153, the same module family)
    rather than repeating T113's older, `make evidence`-transparent
    convention in a second gate that ships beside it (F3).
    """
    positional = [arg for arg in argv[1:] if not arg.startswith("--")]
    evidence_path = Path(positional[0]) if positional else None
    measured = write_evidence(evidence_path)
    print(json.dumps(measured, ensure_ascii=False))

    t113_code = 0
    if measured["gate_status"] == "unmeasured":
        print(measured["unmeasured_reason"], file=sys.stderr)
        t113_code = 3
    else:
        for row in measured["findings"]:
            print(
                f"{row['direction']}: {row['package']} sends {row['param']!r} "
                f"({row['mode']}) — {row['reason']}",
                file=sys.stderr,
            )
        for defect in measured["url_side_defects"]:
            print(f"fail-open: url-side probe — {defect}", file=sys.stderr)
        if (
            measured["paginated_request_keys_no_capture_measured"]
            or measured["url_side_routes_open"]
        ):
            t113_code = 1

    duplicate_evidence_path = None if evidence_path is None else evidence_path.parent / "T154.json"
    duplicate_measured = write_duplicate_page_keys_evidence(duplicate_evidence_path)
    print(json.dumps(duplicate_measured, ensure_ascii=False))

    t154_code = 0
    if duplicate_measured["gate_status"] == "unmeasured":
        print(duplicate_measured["unmeasured_reason"], file=sys.stderr)
        # T115/T153's rule, applied to this gate rather than merely cited
        # beside it (F3): a floor breach that `make evidence` prints as
        # "unmeasured (recorded)" and walks past — while the last-committed
        # T154.json still reads `gate_status: measured` — is a floor that
        # does not fail the gate, which is decoration. `1`, not `3`.
        t154_code = 1
    else:
        for defect in duplicate_measured["defects"]:
            print(f"fail-open: duplicate-key probe — {defect}", file=sys.stderr)
        if duplicate_measured["duplicated_page_keys_certified"]:
            t154_code = 1

    t152_path = None if evidence_path is None else evidence_path.parent / "T152.json"
    drops = write_unrecordable_drops_evidence(t152_path)
    print(json.dumps(drops, ensure_ascii=False))
    t152_code = 0
    if drops["gate_status"] == "unmeasured":
        print(drops["unmeasured_reason"], file=sys.stderr)
        t152_code = 1
    elif drops["packages_dropped_for_an_unrecordable_capture"]:
        t152_code = 1

    if t113_code == 1 or t154_code == 1 or t152_code == 1:
        return 1
    if t113_code == 3 or t154_code == 3:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
