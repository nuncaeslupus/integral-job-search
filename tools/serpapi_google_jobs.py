#!/usr/bin/env python3
"""Search Google Jobs through SerpApi and keep only the adverts not seen before.

Deliberately NOT a connector: a connector may not carry a credential
(`src/integral/connectors/_base.py`), and SerpApi needs a key. The key is the
user's own and lives outside the clone, never in it:

    $SERPAPI_KEY                                  (wins when set), else
    <store>/profiles/<profile>/secrets/serpapi.env  (a line `SERPAPI_KEY=...`)

Google Jobs only answers job-intent queries in the page language, so the
default queries are Spanish ("ia ingeniero", not "AI engineer"). Override them
with `--query` (repeatable) or `<profile>/search/google_jobs.json`
(`{"queries": [...], "location": "..."}`).

Results go to `<profile>/search/google_jobs/<date>.jsonl`; `seen.jsonl` beside it
remembers every company+title already reported; `<date>-new.jsonl` holds only
the ones not seen before.

Usage:
    uv run python tools/serpapi_google_jobs.py --profile ivan
    uv run python tools/serpapi_google_jobs.py --profile ivan --query "agentes ia" --pages 2
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ENDPOINT = "https://serpapi.com/search.json"
DEFAULT_LOCATION = "Barcelona, Catalonia, Spain"
DEFAULT_QUERIES = (
    "ia ingeniero",
    "ingeniero inteligencia artificial",
    "desarrollador ia",
    "ia python",
    "agentes ia",
    "ia generativa",
    "ingeniero ia remoto",
)

#: Re-posting boards: their link is a copy, so any other apply option wins.
AGGREGATOR_HOSTS = (
    "jooble.org",
    "jobleads.com",
    "talent.com",
    "jobijoba",
    "whatjobs",
    "trabajo.org",
    "jobatus",
    "jobilize",
    "spainjobs.io",
    "ingenierojob",
    "expertini",
    "buscojobs",
    "bebee.com",
    "jobrapido",
    "glassdoor",
    "indeed.com",
    "linkedin.com",
)

#: Google's name for where the job is.
PLACE_FIELD = "location"

Fetch = Callable[[str], Mapping[str, Any]]


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def is_aggregator(url: str) -> bool:
    host = _host(url)
    return any(mark in host for mark in AGGREGATOR_HOSTS)


def pick_link(job: Mapping[str, Any]) -> str:
    """The employer's or ATS's own link when Google lists one, else the first."""
    links = [str(o.get("link", "")) for o in job.get("apply_options") or [] if o.get("link")]
    for link in links:
        if not is_aggregator(link):
            return link
    if links:
        return links[0]
    return str(job.get("share_link", ""))


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9+#]+", " ", text.lower()).strip()


def job_ident(company: str, title: str) -> str:
    return f"{_norm(company)}|{_norm(title)}"


def parse_results(payload: Mapping[str, Any], query: str) -> list[dict[str, Any]]:
    rows = []
    for job in payload.get("jobs_results") or []:
        ext = job.get("detected_extensions") or {}
        company = str(job.get("company_name", ""))
        title = str(job.get("title", ""))
        rows.append(
            {
                "ident": job_ident(company, title),
                "title": title,
                "company": company,
                "place": job.get(PLACE_FIELD, ""),
                "via": job.get("via", ""),
                "posted": ext.get("posted_at", ""),
                "schedule": ext.get("schedule_type", ""),
                "salary": ext.get("salary", ""),
                "link": pick_link(job),
                "query": query,
            }
        )
    return rows


def read_key(profile_dir: Path, env: Mapping[str, str]) -> str | None:
    if env.get("SERPAPI_KEY"):
        return env["SERPAPI_KEY"].strip()
    path = profile_dir / "secrets" / "serpapi.env"
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == "SERPAPI_KEY" and value.strip():
            return value.strip().strip("\"'")
    return None


def search(
    fetch: Fetch, key: str, queries: Iterable[str], area: str, pages: int
) -> list[dict[str, Any]]:
    """Every row of every page, first occurrence of each company+title kept."""
    out: dict[str, dict[str, Any]] = {}
    for query in queries:
        token = None
        for _ in range(pages):
            params = {"engine": "google_jobs", "q": query, "location": area}
            params.update({"hl": "es", "gl": "es", "api_key": key})
            if token:
                params["next_page_token"] = token
            payload = fetch(ENDPOINT + "?" + urllib.parse.urlencode(params))
            for row in parse_results(payload, query):
                kept = out.setdefault(row["ident"], row)
                if is_aggregator(kept["link"]) and row["link"] and not is_aggregator(row["link"]):
                    kept["link"] = row["link"]
            token = (payload.get("serpapi_pagination") or {}).get("next_page_token")
            if not token:
                break
    return list(out.values())


def load_seen(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return {
        json.loads(line)["ident"]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }


def _http_fetch(url: str) -> Mapping[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": "integral-job-search"})  # noqa: S310  https only
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310  https only
            data: Mapping[str, Any] = json.loads(response.read().decode("utf-8"))
            return data
    except urllib.error.HTTPError as exc:
        # Never echo the URL: it carries the key.
        raise SystemExit(f"SerpApi answered HTTP {exc.code}") from None


def main(argv: list[str] | None = None, *, fetch: Fetch = _http_fetch) -> int:
    from integral.state_home import StateHomeRefused, candidate_root, ensure_outside_a_work_tree

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--query", action="append", help="repeatable; replaces the defaults")
    parser.add_argument("--location", dest="area")
    parser.add_argument("--pages", type=int, default=1, help="pages per query (1 search each)")
    parser.add_argument("--root", type=Path, help="store root (default: $INTEGRAL_HOME)")
    args = parser.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9._-]+", args.profile) or args.profile.startswith("."):
        print(f"not a profile handle: {args.profile!r}", file=sys.stderr)
        return 2
    try:
        profile_dir = ensure_outside_a_work_tree(
            (args.root or candidate_root()) / "profiles" / args.profile, source="--profile"
        )
    except StateHomeRefused as exc:
        print(exc, file=sys.stderr)
        return 2
    if not profile_dir.is_dir():
        print(f"no profile at {profile_dir}", file=sys.stderr)
        return 2
    key = read_key(profile_dir, os.environ)
    if not key:
        print(
            "no key: set SERPAPI_KEY or write secrets/serpapi.env in the profile", file=sys.stderr
        )
        return 2

    config_path = profile_dir / "search" / "google_jobs.json"
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    queries = args.query or config.get("queries") or list(DEFAULT_QUERIES)
    area = args.area or config.get("location") or DEFAULT_LOCATION

    rows = search(fetch, key, queries, area, max(1, args.pages))
    out_dir = profile_dir / "search" / "google_jobs"
    out_dir.mkdir(parents=True, exist_ok=True)
    seen_path = out_dir / "seen.jsonl"
    seen = load_seen(seen_path)
    fresh = [row for row in rows if row["ident"] not in seen]

    today = datetime.now(UTC).date().isoformat()
    with (out_dir / f"{today}.jsonl").open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(f"{len(rows)} results, {len(fresh)} new ({len(queries)} queries x {args.pages} page(s))")
    new_path = out_dir / f"{today}-new.jsonl"
    with new_path.open("a", encoding="utf-8") as fh:
        for row in fresh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    # Only once the new adverts are on disk: a failed write leaves them unseen.
    with seen_path.open("a", encoding="utf-8") as fh:
        for row in fresh:
            fh.write(json.dumps({"ident": row["ident"], "first_seen": today}) + "\n")
    # Adverts are written, not printed: CodeQL reads salary/place as private data.
    print(f"new adverts in {new_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
