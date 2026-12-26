"""Step 9 in one command: from the stored profile to the page the candidate reads.

    uv run python -m integral.ranking_run --root <profiles root> --handle <handle> \\
        [--preview | --present] [--limit 5] [--offset 0] [--phrase "..."] \\
        [--rate USD 0.9 2026-10-01 "<source>"]

`run` ranks: `pricing_inputs`, `rankable_dimensions`, `candidate_for` per offer,
`fit_candidates`, `fits_for_store`, `rank`, `annotate`. `build_page` presents one
group of it: `partition`, `explain`, `render`, `shown_notes`, `standing_for_store`.
Every rule stays in the function that owns it; this module only calls them in order.

Three modes. The default stores the ranking and prints the page. `--preview` stores
no ranking and records nothing: it names the offers that still need an employer brief.
`--present` shows only the offers a brief clears, stores the ranking and records the
batch with its standing lines. A run whose ranking says nothing new keeps the stored
one, so showing the next group does not open a new cycle.

Exit codes: 0 done; 1 an input is missing (the step that makes it is named) or
`--present` had no offer to show; 2 no such profile, or an argument or a stored record
that cannot be used.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from integral import step_runtime
from integral.applications import prior
from integral.canonical_ad import primary_offer
from integral.cv_store import CVStoreError
from integral.dimensions import ad_side, load_dimensions
from integral.employer_brief import is_briefed
from integral.explain import ExplanationError, explain
from integral.extraction import OfferExtraction
from integral.fit import fit_candidates
from integral.identity import IdentityError, ProfileStore, cli_profiles_root
from integral.lifecycle import LifecycleError
from integral.offers import Offer, OfferError, SkippedOffer, load_offers
from integral.pay_normalise import (
    DatedRate,
    PayNormaliseError,
    PayReading,
    RateTable,
    _published,
    annotate,
    candidate_for,
)
from integral.presentation import DEFAULT_LIMIT, one_line, page_ids, render
from integral.presentation_log import Withheld, partition, present, shown_notes, withheld_line
from integral.process_spec import load_steps
from integral.profile import EvidenceLog, ProfileError
from integral.profile_standing import Standing, standing_for_store
from integral.rank import (
    FIT_DIMENSIONS,
    Candidate,
    RankingError,
    missing_inputs,
    rank,
    rankable_dimensions,
    unseparated_units,
    weights_for_currency,
    write_ranking,
)
from integral.recurring_adverts import recurring_since
from integral.sourcing_exclusions import load_exclusions
from integral.stack_fit import StackFitError, fits_for_store
from integral.stated_pricing import pricing_inputs


class RankingRunError(Exception):
    """The run cannot go on; the message says why."""


class MissingInputError(RankingRunError):
    """An input this step reads is not there; the message names the step that makes it."""


@dataclass(frozen=True)
class RankingRun:
    ranking: dict[str, Any]
    candidates: list[Candidate]
    offers: dict[str, Offer]
    stack: dict[str, dict[str, Any]]
    weights: dict[str, Any]
    #: `{offer_id: why}`: pay that could not be put in the ranking's currency.
    refused: dict[str, str]
    #: Stored offers that could not be read at all.
    unreadable: tuple[SkippedOffer, ...]


@dataclass(frozen=True)
class Page:
    show: list[str]
    held: list[Withheld]
    #: Offers of this group with no brief that clears them; with `cleared_only`, not shown.
    unbriefed: list[str]
    text: str
    notes: list[str]
    standing: Standing


def _step(step_id: str) -> str:
    step = next(s for s in load_steps().steps if s.id == step_id)
    return f"step {step.n} ({step.id})"


def _live_offers(view: step_runtime.ProfileView) -> dict[str, Offer]:
    """The live adverts by id, each read from the employer's own copy when one was fetched."""
    primaries = (primary_offer(view.store, o.id) for o in step_runtime.undecided_adverts(view))
    return {offer.id: offer for offer in primaries}


def _inputs(view: step_runtime.ProfileView) -> tuple[dict[str, Offer], list[OfferExtraction]]:
    """The live offers and what step 8 read in each, or `MissingInputError` naming every gap."""
    steps = load_steps()
    present_now = step_runtime.present_artefacts(view, steps)
    gaps = []
    if "constraints" not in present_now:
        gaps.append(f"the constraints are not settled: run {_step('constraints')}")
    offers = _live_offers(view)
    if not offers:
        gaps.append(f"no new or shortlisted advert is stored: run {_step('sourcing')}")
    extractions = []
    unread = []
    for offer_id in offers:
        reading = step_runtime.dimension_reading(view, offer_id)
        try:
            if reading is not None:
                extractions.append(OfferExtraction.model_validate(reading))
                continue
        except ValidationError:
            pass
        unread.append(offer_id)
    if unread:
        gaps.append(
            f"{len(unread)} live advert(s) have no usable extraction: "
            f"run {_step('understanding')} on {', '.join(unread)}"
        )
    if gaps:
        raise MissingInputError("; ".join(gaps))
    return offers, extractions


def _currency(
    store: ProfileStore, weights: Mapping[str, Any], offers: Mapping[str, Offer]
) -> tuple[str | None, str]:
    """`(the ranking's currency, the one pay is put in)`.

    The weights' currency, else the candidate's own. With neither, pay can only be
    compared as published, so every published figure must share one currency.
    """
    fields = store.read_json("profile", "constraints.json").get("fields") or {}
    known = weights.get("currency") or (fields.get("salary") or {}).get("currency")
    if known:
        return known, known
    published = (_published(offer)[0] for offer in offers.values())
    found = sorted({salary.currency for salary in published if salary and salary.currency})
    if len(found) > 1:
        raise MissingInputError(
            f"the adverts pay in {', '.join(found)} and the profile names no currency to "
            f"compare them in: run {_step('constraints')}"
        )
    # With nothing published there is no figure to convert, so the target is never used.
    return None, found[0] if found else "EUR"


def run(store: ProfileStore, *, at: str, rates: Sequence[DatedRate] = ()) -> RankingRun:
    """Rank every live offer in the store. Stores no ranking (see `keep`)."""
    view = step_runtime.ProfileView(store)
    offers, extractions = _inputs(view)
    traits, weights = pricing_inputs(store)
    currency, target = _currency(store, weights, offers)
    table = RateTable(target, tuple(rates))
    ad_dimensions = [dimension.id for dimension in ad_side(load_dimensions())]
    dimensions = rankable_dimensions(ad_dimensions, weights, currency)

    candidates: list[Candidate] = []
    readings: list[PayReading] = []
    refused: dict[str, str] = {}
    for extraction in extractions:
        offer = offers[extraction.offer_id]
        try:
            candidate, reading = candidate_for(
                offer, extraction, dimensions=dimensions, table=table
            )
        except PayNormaliseError as error:
            refused[offer.id] = str(error)
            continue
        candidates.append(candidate)
        readings.append(reading)
    if not candidates:
        reasons = "; ".join(refused.values())
        raise RankingRunError(f"no live offer can be ranked: {reasons}")

    candidates = fit_candidates(store, candidates)
    stack = fits_for_store(store, [candidate.offer_id for candidate in candidates])
    ranking = rank(
        candidates,
        dimensions=[*dimensions, *FIT_DIMENSIONS],
        revision=EvidenceLog(store).revision(),
        weights=weights,
        at=at,
        currency=currency,
        stack=stack,
        traits=traits,
    )
    return RankingRun(
        ranking=annotate(ranking, readings, table),
        candidates=candidates,
        offers=offers,
        stack=stack,
        weights=weights,
        refused=refused,
        unreadable=load_offers(store).skipped,
    )


def keep(store: ProfileStore, ranking: Mapping[str, Any]) -> str:
    """Store the ranking and return its `run_id`, unless the newest one already says the same.

    A ranking opens step 10's cycle, so a second copy of the one on screen would put
    what the candidate has said about it in the past.
    """
    view = step_runtime.ProfileView(store)
    stored, _ = step_runtime._rankings(view)
    newest = stored[-1][1] if stored and not step_runtime._ranking_gaps(view) else None
    if newest is not None:
        fresh = json.loads(json.dumps(ranking))
        if {**fresh, "run_id": newest["run_id"]} == newest:
            return str(newest["run_id"])
    write_ranking(store, ranking)
    return str(ranking["run_id"])


def build_page(
    store: ProfileStore,
    result: RankingRun,
    *,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    cleared_only: bool = False,
) -> Page:
    """One group of the ranking as the candidate reads it. Records nothing.

    `cleared_only` keeps back every offer with no employer brief that clears it.
    """
    language = store.identity().language
    ids = page_ids(result.ranking, limit, offset)
    show, held = partition(store, ids)
    exclusions = load_exclusions(store)
    stated = frozenset(exclusion.about for exclusion in exclusions)
    unbriefed: list[str] = []
    while True:
        new = [i for i in show if not is_briefed(store, i, stated, exclusions)]
        unbriefed += new
        if not (cleared_only and new):
            break
        # Partition again without them: a copy of an offer that is not shown is no repeat.
        ids = [i for i in ids if i not in new]
        show, held = partition(store, ids)
    weights = weights_for_currency(result.weights, result.ranking["currency"])
    text = render(
        result.ranking,
        list(result.offers.values()),
        explanations=explain(result.ranking, result.candidates, weights),
        limit=limit,
        offset=offset,
        language=language,
        recurring={i: month for i in show if (month := recurring_since(store, result.offers[i]))},
        show=show,
    )
    return Page(
        show=show,
        held=held,
        unbriefed=unbriefed,
        text=text,
        notes=shown_notes(store, show),
        standing=standing_for_store(store, result.stack, show, language=language),
    )


def _name(offer: Offer) -> str:
    parts = [one_line(offer.title or "") or "untitled", one_line(offer.company or "")]
    return ", ".join(part for part in parts if part)


def _to_say(store: ProfileStore, result: RankingRun, page: Page, now: datetime) -> list[str]:
    """What has to be said beside the cards, one fact a line."""
    ranking = result.ranking
    skipped: list[str] = []
    lines = [withheld_line(page.held), *page.notes]
    lines += prior(store, page.show, now=now, skipped=skipped) + skipped
    lines += [f"pay of {_name(result.offers[i])}: {ranking['pay'][i]['note']}" for i in page.show]
    lines += [
        f"not ranked: {_name(result.offers[i])} ({i}): {why}" for i, why in result.refused.items()
    ]
    lines += [f"not readable: {s.offer_id}: {s.reason}" for s in result.unreadable]
    reasons = ranking["unpriced_trait_dimensions"]["reasons"]
    lines += [f"said but not priced: {name} ({why})" for name, why in reasons.items()]
    if ranking["priced_by"]["stated"]:
        lines.append(f"priced by a statement: {', '.join(ranking['priced_by']['stated'])}")
    if ranking["degenerate"] is not None:
        lines.append(f"no offer has a total: {json.dumps(ranking['degenerate'])}")
    entries = missing_inputs(ranking, result.candidates)
    lines += [f"missing input: {json.dumps(entry)}" for entry in entries[:2]]
    if not entries and unseparated_units(ranking):
        lines.append("some offers are level on everything held: nothing is missing")
    return [one_line(line) for line in lines if line]


def report(
    store: ProfileStore, result: RankingRun, page: Page, *, now: datetime, status: str
) -> str:
    ranking = result.ranking
    head = (
        f"Ranking: level {ranking['level']}, currency {ranking['currency'] or 'not known'}, "
        f"{len(ranking['pareto'])} in order, {len(ranking['dominated'])} dominated, "
        f"{len(result.refused)} not ranked. {status}"
    )
    ids = [f"{i}  {_name(result.offers[i])}" for i in page.show] or ["none"]
    sections = [
        head,
        f"== The list ==\n{page.text}",
        "== Offers on the list, in order ==\n" + "\n".join(ids),
        "== Say with the list ==\n" + "\n".join(_to_say(store, result, page, now)),
        f"== Say after the cards ==\n{page.standing.strengths}\n{page.standing.widen}",
    ]
    if page.unbriefed:
        names = [f"{i}  {_name(result.offers[i])}" for i in page.unbriefed]
        sections.append("== No employer brief clears these ==\n" + "\n".join(names))
    return "\n\n".join(sections)


def _group_size(value: str) -> int:
    size = int(value)
    if size < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return size


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m integral.ranking_run", description="Rank the live offers (step 9)."
    )
    parser.add_argument("--root", default=None, help="profiles root (default: the state home's)")
    parser.add_argument("--handle", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="store no ranking, record nothing")
    mode.add_argument("--present", action="store_true", help="record the briefed offers as shown")
    parser.add_argument("--limit", type=_group_size, default=DEFAULT_LIMIT, help="cards at once")
    parser.add_argument("--offset", type=int, default=0, help="which group of cards, from 0")
    parser.add_argument("--phrase", default=None, help="kept with the batch --present records")
    parser.add_argument(
        "--rate",
        nargs=4,
        action="append",
        default=[],
        metavar=("CURRENCY", "PER_UNIT", "DATE", "SOURCE"),
        help="units of the ranking's currency for one CURRENCY, on DATE, from SOURCE",
    )
    args = parser.parse_args(argv)
    root = cli_profiles_root(args.root)
    try:
        store = ProfileStore(root, args.handle)
        store.identity()
    except IdentityError as error:
        print(f"ranking_run: no such profile {args.handle!r}: {error}", file=sys.stderr)
        return 2

    now = datetime.now(UTC)
    try:
        rates = [DatedRate(code, float(unit), day, src) for code, unit, day, src in args.rate]
        result = run(store, at=now.isoformat(), rates=rates)
        page = build_page(
            store, result, limit=args.limit, offset=args.offset, cleared_only=args.present
        )
        recorded = args.present and bool(page.show)
        status = "Not stored."
        if recorded or not (args.preview or args.present):
            status = f"Stored as run {keep(store, result.ranking)}."
        status += " Recorded as shown." if recorded else " Not recorded as shown."
        text = report(store, result, page, now=now, status=status)
        if recorded:
            at = datetime.now(UTC).isoformat()
            present(store, page.show, at=at, phrase=args.phrase, standing=page.standing)
    except MissingInputError as error:
        print(f"ranking_run: {error}", file=sys.stderr)
        return 1
    except (
        RankingRunError,
        RankingError,
        PayNormaliseError,
        ExplanationError,
        IdentityError,
        LifecycleError,
        OfferError,
        ProfileError,
        CVStoreError,
        StackFitError,
        OSError,
        ValueError,
    ) as error:
        print(f"ranking_run: {error}", file=sys.stderr)
        return 2
    print(text)
    if args.present and not recorded:
        print("ranking_run: no offer of this group can be shown", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
