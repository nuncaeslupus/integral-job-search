"""T344 — an offer reaches the candidate's decision with a brief on its real employer.

Two failures met on 2026-10-16: an aggregator re-posting an advert under its own
name, and a posting closed at the source while aggregators still showed it. The
session does the browsing (gated on `integral.robots.Robots().allows(url)`); this
module only records what it found and reads the record back. No network code.

A brief is `offers/briefs/<offer_id>.json`. "Presented to the candidate" is not
re-recorded: it is `presentations.jsonl`'s `offer_ids` (`presentation_log.present`).

An offer counts as briefed when its brief is complete, was checked against every
exclusion the candidate has stated *now* (a topic ruled out after the brief was
written makes it stale), trips none of them when compared again at read time, and is
not known to be closed at the source unless the offer is also marked `expired`.

The brief is deliberately not ordered against the presentation: a re-check of a stale
brief, or a brief for an offer shown before this gate existed, is necessarily written
after the offer was first shown, and refusing it would leave only a backdated
`checked_at` as the route to zero. What stops a made-up date is `recorded_at`, stamped
by `record_brief`: a `checked_at` later than the moment of writing is refused.

    uv run python -m integral.employer_brief record --id H --offer O --employer … …
    uv run python -m integral.employer_brief show --id H --offer O
    uv run python -m integral.employer_brief missing --id H
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import ValidationError, field_validator

from integral.identity import (
    IdentityError,
    ProfileStore,
    cli_profiles_root,
    jsonl_lines,
)
from integral.lifecycle import load_lifecycle_offer
from integral.offers import Offer, Strict, load_offer
from integral.presentation_log import PRESENTATIONS
from integral.sourcing_exclusions import Candidate, Exclusion, load_exclusions, ruled_out_by

Tri = Literal["true", "false", "unknown"]
ResolvedVia = Literal["apply_link", "advert_wording", "same_as_listed"]


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _parts(offer_id: str) -> tuple[str, str, str]:
    return ("offers", "briefs", f"{offer_id}.json")


class EmployerBrief(Strict):
    offer_id: str
    real_employer: str
    resolved_via: ResolvedVia
    source_posting_url: str | None = None
    live_at_source: Tri
    checked_at: str
    #: Stamped by `record_brief`, never typed: when the brief was written.
    recorded_at: str | None = None
    what_they_do: str
    sector: str
    #: Every exclusion `about` compared, and the ones the real employer tripped.
    exclusions_compared: tuple[str, ...]
    exclusions_tripped: tuple[str, ...] = ()
    #: "<value or estimate> — <source>", or "not published".
    pay: str
    hires_in_candidate_country: Tri

    @field_validator("real_employer", "what_they_do", "sector", "pay", "checked_at")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank")
        return value

    @field_validator("checked_at")
    @classmethod
    def _iso(cls, value: str) -> str:
        if _when(value) is None:
            raise ValueError("checked_at is not ISO-8601")
        return value


def save_brief(store: ProfileStore, brief: EmployerBrief) -> None:
    store.write_json(brief.model_dump(mode="json"), *_parts(brief.offer_id))


def load_brief(store: ProfileStore, offer_id: str) -> EmployerBrief | None:
    """The brief, or `None` when absent or unreadable (an unreadable brief is no brief)."""
    try:
        return EmployerBrief.model_validate(store.read_json(*_parts(offer_id)))
    except (IdentityError, ValidationError, OSError, ValueError):
        return None


def _tripped(
    offer: Offer,
    real_employer: str,
    what_they_do: str,
    sector: str,
    exclusions: tuple[Exclusion, ...],
) -> tuple[str, ...]:
    """The exclusions the real employer trips, computed from the words, never read back."""
    # The brief's own words are a region of their own: appended to the advert they would
    # land inside its last section, which `topic_text` strips (T227).
    advert = Candidate(
        offer_id=offer.id, title=offer.title, text=offer.text, employer=real_employer
    )
    said = Candidate(offer_id=offer.id, text=f"{what_they_do}\n{sector}", employer=real_employer)
    return tuple(
        dict.fromkeys((*ruled_out_by(advert, exclusions), *ruled_out_by(said, exclusions)))
    )


def record_brief(
    store: ProfileStore,
    offer_id: str,
    *,
    real_employer: str,
    resolved_via: ResolvedVia,
    live_at_source: Tri,
    checked_at: str,
    what_they_do: str,
    sector: str,
    pay: str,
    hires_in_candidate_country: Tri,
    source_posting_url: str | None = None,
) -> EmployerBrief:
    """Write the brief; the exclusion comparison is computed here, never typed."""
    offer = load_offer(store, offer_id)
    exclusions = load_exclusions(store)
    tripped = _tripped(offer, real_employer, what_they_do, sector, exclusions)
    brief = EmployerBrief(
        offer_id=offer_id,
        real_employer=real_employer,
        resolved_via=resolved_via,
        source_posting_url=source_posting_url,
        live_at_source=live_at_source,
        checked_at=checked_at,
        recorded_at=datetime.now(UTC).isoformat(),
        what_they_do=what_they_do,
        sector=sector,
        exclusions_compared=tuple(e.about for e in exclusions),
        exclusions_tripped=tuple(tripped),
        pay=pay,
        hires_in_candidate_country=hires_in_candidate_country,
    )
    store.write_json(brief.model_dump(mode="json"), *_parts(offer_id))
    return brief


def _expired(store: ProfileStore, offer_id: str) -> bool:
    try:
        return load_lifecycle_offer(store, offer_id)[1].current_status == "expired"
    except Exception:
        return False


def is_briefed(
    store: ProfileStore, offer_id: str, stated: frozenset[str], exclusions: tuple[Exclusion, ...]
) -> bool:
    """Complete, current, clean against today's exclusions, and not dated in the future."""
    brief = load_brief(store, offer_id)
    if brief is None or not stated <= set(brief.exclusions_compared):
        return False
    if brief.hires_in_candidate_country == "false":
        return False
    try:
        offer = load_offer(store, offer_id)
    except Exception:
        return False
    # Recomputed now, against the exclusions as they stand: a stored verdict is not trusted.
    if _tripped(offer, brief.real_employer, brief.what_they_do, brief.sector, exclusions):
        return False
    checked, recorded = _when(brief.checked_at), _when(brief.recorded_at)
    if checked is None or recorded is None or checked > recorded:
        return False
    if recorded > datetime.now(UTC):
        return False
    if brief.live_at_source == "false":
        return _expired(store, offer_id)
    # Open or unknown without the employer's own posting is "not checked".
    return bool(brief.source_posting_url and brief.source_posting_url.strip())


def presented_without_brief(store: ProfileStore) -> list[str]:
    """`offers_presented_for_decision_without_an_employer_brief`, as the offer ids.

    A presentations row that cannot be read is listed by name, never skipped silently.
    """
    exclusions = load_exclusions(store)
    stated = frozenset(e.about for e in exclusions)
    shown: set[str] = set()
    bad: list[str] = []
    if store.exists(*PRESENTATIONS):
        for n, line in enumerate(
            jsonl_lines(store.read_text(*PRESENTATIONS), label="/".join(PRESENTATIONS)), 1
        ):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            ids = row.get("offer_ids") if isinstance(row, dict) else None
            if not isinstance(ids, list):
                bad.append(f"presentations.jsonl line {n}: unreadable row")
                continue
            shown.update(map(str, ids))
    return bad + [i for i in sorted(shown) if not is_briefed(store, i, stated, exclusions)]


def _main(argv: list[str], *, fetch: Any = None, robots: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="integral.employer_brief")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("record", "show", "missing"):
        p = sub.add_parser(name)
        p.add_argument("--id", required=True, help="the candidate's handle")
        p.add_argument("--root", type=Path, default=None)
        if name != "missing":
            p.add_argument("--offer", required=True)
        if name == "record":
            p.add_argument("--employer", required=True)
            p.add_argument("--resolved-via", required=True, choices=get_args(ResolvedVia))
            p.add_argument("--live", required=True, choices=get_args(Tri))
            p.add_argument("--checked-at", required=True)
            p.add_argument("--what", required=True)
            p.add_argument("--sector", required=True)
            p.add_argument("--pay", required=True)
            p.add_argument("--hires", required=True, choices=get_args(Tri))
            p.add_argument("--source-url", default=None)
            p.add_argument(
                "--no-fetch", action="store_true", help="do not fetch the source posting (#875)"
            )
    args = parser.parse_args(argv)
    store = ProfileStore(cli_profiles_root(args.root), args.id)
    if args.cmd == "missing":
        gaps = presented_without_brief(store)
        print(json.dumps({"offers_presented_for_decision_without_an_employer_brief": gaps}))
        return 1 if gaps else 0
    if args.cmd == "show":
        brief = load_brief(store, args.offer)
        print(brief.model_dump_json(indent=2) if brief else "no brief")
        return 0 if brief else 1
    done = record_brief(
        store,
        args.offer,
        real_employer=args.employer,
        resolved_via=args.resolved_via,
        live_at_source=args.live,
        checked_at=args.checked_at,
        what_they_do=args.what,
        sector=args.sector,
        pay=args.pay,
        hires_in_candidate_country=args.hires,
        source_posting_url=args.source_url,
    )
    print(done.model_dump_json())
    if done.source_posting_url and done.live_at_source != "false" and not args.no_fetch:
        # #875: the employer's own copy becomes the primary one when it is live. Imported
        # here because canonical_ad reads briefs from this module.
        from integral.canonical_ad import resolve_canonical

        kwargs = {k: v for k, v in (("fetch", fetch), ("robots", robots)) if v is not None}
        found = resolve_canonical(store, args.offer, **kwargs)
        print(f"canonical_ad: {found.outcome} primary={found.primary_id} reason={found.reason}")
    return 1 if done.exclusions_tripped else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv[1:]))
