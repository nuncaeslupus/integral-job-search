"""`pagination.mode: next_token` — a JSON listing whose answer names the next page."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from integral.candidate import Aim, CandidateConstraints, Location
from integral.connector_contract import check_fixture
from integral.connectors import (
    Connector,
    ConnectorError,
    ListRequest,
    build_list_requests,
    next_list_request,
    parse_connector,
)
from integral.identity import ProfileStore, create_profile
from integral.relevance import record as record_relevance
from integral.robots import Robots
from integral.sourcing import Response, source

_CONNECTORS = Path(__file__).resolve().parents[1] / "connectors"
AT = "2026-01-01T00:00:00+00:00"
URL = "https://api.board.test/v1/jobs?query={query}&location=Spain"


def _yaml(
    pagination: str = "{mode: next_token, param: pageToken, token_path: nextPageToken, "
    "max_pages: 3}",
    url: str = URL,
) -> str:
    return (
        "site: board\nlocale: es\nversion: '1.0.0'\nlast_verified: '2026-12-15'\n"
        f"list:\n  url_pattern: '{url}'\n  pagination: {pagination}\n"
        "  from_json:\n    items: jobs\n"
        "    fields: {title: title, company: company.title, detail_url: url, text: body}\n"
    )


def _page(n: int, token: str | None) -> str:
    body: dict[str, object] = {
        "jobs": [
            {
                "title": f"Python developer {n}",
                "company": {"title": f"Firm {n}"},
                "url": f"https://board.test/view/{n}",
                "body": f"Python role number {n}",
            }
        ]
    }
    if token is not None:
        body["nextPageToken"] = token
    return json.dumps(body)


# ---------------------------------------------------------------------------
# the format


def test_a_next_token_listing_loads_and_builds_only_its_first_page() -> None:
    connector = parse_connector(_yaml())
    requests = build_list_requests(connector, page_count=5, query="python")
    assert [r.url for r in requests] == [
        "https://api.board.test/v1/jobs?query=python&location=Spain"
    ]


@pytest.mark.parametrize(
    ("pagination", "why"),
    [
        ("{mode: next_token, param: pageToken, max_pages: 3}", "token_path is required"),
        ("{mode: query_param, param: p, token_path: next, max_pages: 3}", "each implies"),
        ("{mode: next_token, token_path: next, max_pages: 3}", "param is required"),
        ("{mode: next_token, param: t, token_path: 'a..b', max_pages: 3}", "JSON path"),
    ],
)
def test_a_half_declared_token_is_refused(pagination: str, why: str) -> None:
    with pytest.raises(ConnectorError, match=why):
        parse_connector(_yaml(pagination))


def test_the_token_key_may_not_already_sit_in_the_url() -> None:
    with pytest.raises(ConnectorError, match="pageToken"):
        parse_connector(_yaml(url=URL + "&pageToken=x"))


def test_a_page_placeholder_beside_a_token_is_refused() -> None:
    with pytest.raises(ConnectorError, match="next_token"):
        parse_connector(_yaml(url=URL + "&page={page}"))


def test_a_token_listing_cannot_be_a_browser_capture() -> None:
    text = _yaml().replace("  pagination:", "  client: browser\n  pagination:")
    with pytest.raises(ConnectorError, match="client: browser"):
        parse_connector(text)


def test_a_token_listing_must_read_json() -> None:
    markup = (
        "site: board\nlocale: es\nversion: '1.0.0'\nlast_verified: '2026-12-15'\n"
        f"list:\n  url_pattern: '{URL}'\n"
        "  pagination: {mode: next_token, param: t, token_path: next, max_pages: 2}\n"
        "  item: '.job'\n  fields: {title: {css: 'h2'}}\n"
    )
    with pytest.raises(ConnectorError, match="from_json"):
        parse_connector(markup)


# ---------------------------------------------------------------------------
# the next request


def _first() -> tuple[Connector, ListRequest]:
    connector = parse_connector(_yaml())
    return connector, build_list_requests(connector, query="python")[0]


def test_the_token_is_sent_back_encoded_under_its_key() -> None:
    connector, first = _first()
    following = next_list_request(connector, first, _page(1, "a b&evil=1"))
    assert following is not None
    query = parse_qs(urlsplit(following.url).query)
    assert query == {"query": ["python"], "location": ["Spain"], "pageToken": ["a b&evil=1"]}
    # a third page replaces the token rather than adding a second one
    third = next_list_request(connector, following, _page(2, "t3"))
    assert third is not None
    assert parse_qs(urlsplit(third.url).query)["pageToken"] == ["t3"]


@pytest.mark.parametrize(
    "body", [_page(1, None), _page(1, ""), _page(1, "  "), "not json", _page(1, "\ud800")]
)
def test_no_token_ends_the_listing(body: str) -> None:
    connector, first = _first()
    assert next_list_request(connector, first, body) is None


def test_other_modes_never_chain() -> None:
    connector = parse_connector(_yaml("{mode: none, max_pages: 1}"))
    first = build_list_requests(connector, query="python")[0]
    assert next_list_request(connector, first, _page(1, "t2")) is None


# ---------------------------------------------------------------------------
# sourcing walks the chain


def _package(tmp: Path, text: str | None = None) -> Path:
    package = tmp / "connectors" / "board_es"
    (package / "fixture").mkdir(parents=True)
    (package / "connector.yaml").write_text(text or _yaml(), encoding="utf-8")
    shutil.copy(_CONNECTORS / "greenhouse_en" / "meta.yaml", package / "meta.yaml")
    meta = (package / "meta.yaml").read_text(encoding="utf-8").replace("GLOBAL", "ES")
    (package / "meta.yaml").write_text(meta, encoding="utf-8")
    (package / "fixture" / "list.html").write_text(_page(0, "t1"), encoding="utf-8")
    return package.parent


def _run(
    tmp: Path, pages: dict[str | None, str], page_count: int, text: str | None = None
) -> tuple[int, list[str]]:
    directory = _package(tmp, text)
    create_profile(tmp / "p", "Test", handle="test", language="es", fiction=True)
    record_relevance(ProfileStore(tmp / "p", "test"), 0.0)  # the filter is not under test here
    store = ProfileStore(tmp / "p", "test")
    asked: list[str] = []

    def fetch(request: ListRequest) -> Response:
        asked.append(request.url)
        if not request.url.startswith("https://api.board.test/"):
            return Response(404, "")
        token = parse_qs(urlsplit(request.url).query).get("pageToken", [None])[0]
        slug = urlsplit(request.url).path.split("/")[2]  # /v1/<slug>/jobs, when there is one
        page = pages.get(f"{slug}:{token}") or pages[token]
        return Response(404, "") if page == "404" else Response(200, page)

    run = source(
        store,
        CandidateConstraints(
            location=Location(state="stated", country="ES", accepts_onsite_in_country=True)
        ),
        Aim(state="stated", terms=("python",)),
        fetch=fetch,
        at=AT,
        directory=directory,
        page_count=page_count,
        robots=Robots(fetch=lambda url: "User-agent: *\nAllow: /\n"),
    )
    return run.added, [u for u in asked if u.startswith("https://api.board.test/")]


def test_sourcing_follows_tokens_until_the_last_page(tmp_path: Path) -> None:
    pages = {None: _page(1, "t2"), "t2": _page(2, "t3"), "t3": _page(3, None)}
    added, asked = _run(tmp_path, pages, page_count=10)
    assert added == 3
    assert len(asked) == 3


def test_sourcing_stops_at_the_page_limit(tmp_path: Path) -> None:
    pages = {None: _page(1, "t2"), "t2": _page(2, "t3"), "t3": _page(3, None)}
    added, asked = _run(tmp_path, pages, page_count=2)
    assert (added, len(asked)) == (2, 2)


def test_employers_sharing_a_name_each_get_their_own_page_budget(tmp_path: Path) -> None:
    text = _yaml(url="https://api.board.test/v1/{employer}/jobs?query={query}") + (
        "  employers:\n    one: Same Name\n    two: Same Name\n"
    )
    pages: dict[str | None, str] = {
        "one:None": _page(1, "t2"),
        "one:t2": _page(2, None),
        "two:None": _page(3, "t2"),
        "two:t2": _page(4, None),
    }
    added, asked = _run(tmp_path, pages, page_count=2, text=text)
    assert (added, len(asked)) == (4, 4)


def test_one_employers_404_does_not_end_anothers_chain_of_the_same_name(
    tmp_path: Path,
) -> None:
    text = _yaml(url="https://api.board.test/v1/{employer}/jobs?query={query}") + (
        "  employers:\n    one: Same Name\n    two: Same Name\n"
    )
    pages: dict[str | None, str] = {"one:None": _page(1, "t2"), "one:t2": _page(2, None)}
    pages["two:None"] = "404"
    added, asked = _run(tmp_path, pages, page_count=2, text=text)
    assert (added, len(asked)) == (2, 3)


def test_a_token_listing_with_a_browser_detail_page_is_refused() -> None:
    text = _yaml() + "detail:\n  client: browser\n  fields: {text: {css: 'main'}}\n"
    with pytest.raises(ConnectorError, match=r"detail\.client: browser"):
        parse_connector(text)


def test_a_token_that_repeats_does_not_loop(tmp_path: Path) -> None:
    pages = {None: _page(1, "t2"), "t2": _page(2, "t2")}
    added, asked = _run(tmp_path, pages, page_count=50)
    assert (added, len(asked)) == (2, 2)


# ---------------------------------------------------------------------------
# the contract: the fixture has to show a token


def test_the_contract_wants_a_token_in_the_fixture(tmp_path: Path) -> None:
    package = _package(tmp_path) / "board_es"
    assert check_fixture(package) == []
    for unusable in (_page(0, None), _page(0, "\ud800")):
        (package / "fixture" / "list.html").write_text(unusable, encoding="utf-8")
        assert any("finds no next-page token" in v for v in check_fixture(package))
