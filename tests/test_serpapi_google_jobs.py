"""`tools/serpapi_google_jobs.py`: link choice, dedupe, key handling, no network."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_PATH = Path(__file__).resolve().parents[1] / "tools" / "serpapi_google_jobs.py"
_SPEC = importlib.util.spec_from_file_location("serpapi_google_jobs", _PATH)
assert _SPEC and _SPEC.loader
sgj = importlib.util.module_from_spec(_SPEC)
sys.modules["serpapi_google_jobs"] = sgj
_SPEC.loader.exec_module(sgj)


def _job(title: str, company: str, *links: str) -> dict[str, Any]:
    return {
        "title": title,
        "company_name": company,
        "location": "Barcelona",
        "via": "LinkedIn",
        "detected_extensions": {"posted_at": "hace 2 días"},
        "apply_options": [{"title": "x", "link": link} for link in links],
    }


def test_pick_link_prefers_employer_over_aggregator() -> None:
    job = _job(
        "AI Engineer", "Acme", "https://es.jooble.org/jdp/1", "https://jobs.ashbyhq.com/acme/1"
    )
    assert sgj.pick_link(job) == "https://jobs.ashbyhq.com/acme/1"


def test_pick_link_falls_back_to_first_then_share_link() -> None:
    assert sgj.pick_link(_job("a", "b", "https://es.jooble.org/1")) == "https://es.jooble.org/1"
    assert sgj.pick_link({"share_link": "https://g.co/x"}) == "https://g.co/x"


def test_job_ident_ignores_case_accents_and_punctuation() -> None:
    assert sgj.job_ident("Eurecat", "Ingeniero/a de IA") == sgj.job_ident(
        "EURECAT", "ingeniero a de ía"
    )
    assert sgj.job_ident("Eurecat", "Ingeniero IA") != sgj.job_ident("Eurecat", "Ingeniero Datos")


def test_read_key_env_wins_then_profile_file(tmp_path: Path) -> None:
    assert sgj.read_key(tmp_path, {}) is None
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "serpapi.env").write_text('# c\nSERPAPI_KEY="abc"\n')
    assert sgj.read_key(tmp_path, {}) == "abc"
    assert sgj.read_key(tmp_path, {"SERPAPI_KEY": "env"}) == "env"


def test_main_paginates_dedupes_and_reports_only_new(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = tmp_path / "profiles" / "p"
    profile.mkdir(parents=True)
    calls: list[str] = []
    pages: list[dict[str, Any]] = [
        {
            "jobs_results": [_job("AI Engineer", "Acme", "https://acme.com/1")],
            "serpapi_pagination": {"next_page_token": "T"},
        },
        {"jobs_results": [_job("AI engineer", "ACME"), _job("Dev IA", "Beta")]},
    ]

    def fetch(url: str) -> dict[str, Any]:
        calls.append(url)
        return pages[(len(calls) - 1) % 2]

    argv = ["--profile", "p", "--root", str(tmp_path), "--query", "ia", "--pages", "3"]
    env_key = {"SERPAPI_KEY": "SECRETKEY123"}
    with pytest.MonkeyPatch.context() as mp:
        for name, value in env_key.items():
            mp.setenv(name, value)
        assert sgj.main(argv, fetch=fetch) == 0
        first = capsys.readouterr().out
        assert len(calls) == 2  # stopped when no next_page_token
        assert "next_page_token=T" in calls[1]
        assert "2 results, 2 new" in first
        assert "SECRETKEY123" not in first
        assert sgj.main(argv, fetch=fetch) == 0
        assert "2 results, 0 new" in capsys.readouterr().out

    new = (profile / "search" / "google_jobs").glob("*-new.jsonl")
    assert sum(len(f.read_text().splitlines()) for f in new) == 2
    seen = (profile / "search" / "google_jobs" / "seen.jsonl").read_text().splitlines()
    assert len(seen) == 2 and all("first_seen" in json.loads(line) for line in seen)


def test_main_without_key_fails_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "profiles" / "p").mkdir(parents=True)
    monkeypatch.delenv("SERPAPI_KEY", raising=False)
    assert sgj.main(["--profile", "p", "--root", str(tmp_path)], fetch=lambda u: {}) == 2


def test_job_ident_keeps_plus_and_hash() -> None:
    assert sgj.job_ident("A", "Desarrollador C++") != sgj.job_ident("A", "Desarrollador C#")


def test_search_upgrades_an_aggregator_link_from_a_later_duplicate() -> None:
    pages = iter(
        [
            {"jobs_results": [_job("AI Engineer", "Acme", "https://es.jooble.org/1")]},
            {"jobs_results": [_job("AI Engineer", "Acme", "https://jobs.lever.co/acme/1")]},
        ]
    )
    rows = sgj.search(lambda url: next(pages), "k", ["a", "b"], "Barcelona", 1)
    assert [r["link"] for r in rows] == ["https://jobs.lever.co/acme/1"]


@pytest.mark.parametrize("handle", ["../x", "/abs", ".hidden", "a/b"])
def test_main_refuses_a_handle_that_is_not_one(tmp_path: Path, handle: str) -> None:
    assert sgj.main(["--profile", handle, "--root", str(tmp_path)], fetch=lambda u: {}) == 2


def test_main_refuses_a_root_inside_a_git_work_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "profiles" / "p").mkdir(parents=True)
    monkeypatch.setenv("SERPAPI_KEY", "k")
    monkeypatch.delenv("INTEGRAL_DEV", raising=False)
    assert sgj.main(["--profile", "p", "--root", str(tmp_path)], fetch=lambda u: {}) == 2
