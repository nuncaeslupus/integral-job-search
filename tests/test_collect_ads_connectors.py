"""`collect_ads` reads a board's feed with the connector package's own selectors.

No network: `get` is replaced by the connector's captured fixture, its one stub
description padded past the 400-character floor `record` applies.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("bs4", reason="the optional `collect` extra is not installed here")

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = REPO_ROOT / "connectors" / "weworkremotely_en" / "fixture" / "list.html"


def _collect_ads() -> Any:
    spec = importlib.util.spec_from_file_location(
        "collect_ads_connectors", REPO_ROOT / "tools" / "collect_ads.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["collect_ads_connectors"] = module
    spec.loader.exec_module(module)
    return module


COLLECT = _collect_ads()


def test_weworkremotely_rows_come_from_the_connector_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    padding = (
        "&lt;p&gt;" + "Remote engineering work with a distributed team. " * 6 + "&lt;/p&gt;"
        "&lt;p&gt;" + "Second paragraph about the hiring process. " * 6 + "&lt;/p&gt;"
    )
    feed = FIXTURE.read_text().replace("[fixture excerpt — body truncated, see meta.yaml]", padding)
    monkeypatch.setattr(COLLECT, "get", lambda _session, _url: COLLECT.Page(feed))
    monkeypatch.setattr(COLLECT, "DRAW", "test-draw")

    rows = list(COLLECT.from_weworkremotely(object(), 1))

    assert COLLECT.WWR_CONNECTOR.site == "weworkremotely"
    assert len(rows) == 1
    row = rows[0]
    assert row["source"] == "weworkremotely"
    assert row["company"] == "Toptal"
    assert row["title"] == "Senior Software Engineer for AI-Powered Banking Platform"
    assert row["id"] == "wwr-toptal-senior-software-engineer-for-ai-powered-banking-platform"
    assert row["source_url"].startswith("https://weworkremotely.com/remote-jobs/toptal-")
    assert "<" not in row["text"]
    assert "Remote engineering work" in row["text"]
    # The connector's own `html_text` take flattens the body to one line, and the old
    # BeautifulSoup path kept paragraphs: the corpus rows must keep them.
    lines = row["text"].split("\n")
    assert any(line.startswith("Remote engineering work") for line in lines)
    assert any(line.startswith("Second paragraph") for line in lines)
