"""T44 — the offer card: a template filled from the normalised offer JSON.

Step 9: *"Presentation is half the specification, not a rendering detail. An
ordering nobody can read is not a result."* Three rules from that section are
what this module is, and each is a distinct way a card can lie.

**A provisional ranking says so, once.** L1 ranks on hard constraints and pay,
with no preference weights behind it. Shown unlabelled it reads as the tool's
considered order of the market, which is a claim nothing has earned yet —
`provisional_rankings_unlabelled` is the count of times that happens. Said once
per page, not per card: a warning repeated on every offer stops being read.

**Unknown is shown as unknown.** *"An advert silent on hours is not an advert
promising good ones."* A blank cell, a dash, or a plausible default all read as
a fact the employer stated. So does an unstated salary shown as a figure: §5.2
gives `salary.stated` precisely so an estimate cannot be laundered into a claim,
and this honours it by showing `unknown` even when `min` carries a number.

**The card is filled, not written.** *"Built once, filled fast, never assembled
a paragraph at a time by a model."* `string.Template` and nothing else, so
rendering the same offer twice is byte-identical — which is the mechanical form
of "no model wrote this", and the only form a test can check.

**The one line includes the bad part.** *"full remote, pay is good, but it is a
gun factory."* It is built from T19's drivers: the dimension that most raised
this offer's salary-equivalent total, then `but` and the one that most lowered
it, each quoting the advert's own words and priced in €/month. A line assembled
from the largest positive driver alone would be the good half of an account the
tool already has both halves of.

**Stated ceiling — `hours` and `contract` can only ever render `unknown`.**
Step 9 lists them among the bullets and §5.2's normalised offer has no field for
either, so no connector can supply one. Rendering them anyway, as `unknown`, is
the honest reading of both documents at once: the bullet the candidate was
promised is there, and it says the only true thing available. Making it say more
is a change to §5.2's offer contract, not to this template.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from string import Template
from typing import Any

from integral import strings
from integral.eligibility import Reading
from integral.enrichment import NOT_FROM_THE_ADVERT, OutsideFinding
from integral.explain import explain
from integral.offers import Location, Offer, Salary
from integral.pay import NetEstimate
from integral.profile import ProfileRevision
from integral.rank import Candidate, point_band, rank
from integral.stack_fit import summary_line

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T44.json"
DEFAULT_T87_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T87.json"

#: What an advert did not say. One token, so a reader learns it once and a test
#: can count it — "not stated", "n/a" and "—" scattered across four bullets are
#: four things to recognise, and one of them will eventually read as a value.
#: T107. Every candidate-facing string below is the catalogue's **source**
#: text, kept as a module constant so nothing importing one has to change and
#: so the gates that match exact bytes keep matching. `_t(key, language)` is
#: what a page rendered in the candidate's own language calls instead — it
#: returns the same bytes for the source language, so `render()` with no
#: `language` behaves exactly as it did before this seam existed.
_CATALOGUE = strings.load()
SOURCE_LANGUAGE: str = _CATALOGUE["source_language"]


def _t(key: str, language: str | None = None) -> str:
    """The candidate-facing string `key`, in `language` (default: the source).

    Falls back to the source text when a language has no fresh translation —
    silently in the string and loudly in `untranslated()`, because splicing an
    apology into a sentence corrupts the very bytes the page's own checks match
    on. Ask once, tell the candidate once.
    """
    return strings.text(_CATALOGUE, key, language or SOURCE_LANGUAGE)


def untranslated(language: str) -> list[str]:
    """Which strings this language cannot serve, so a session can say so once."""
    return strings.fallbacks(_CATALOGUE, language)


UNKNOWN = _t("unknown")

#: Said once per page when the ranking is L1, and never when it is not — the
#: label is a claim about *this* ranking, so it is as wrong when untrue as its
#: absence is when true. Step 9 also asks what would sharpen it, in the same line.
PROVISIONAL_LABEL = _t("provisional_label")

#: "Show a handful at a time, not forty."
DEFAULT_LIMIT = 5

#: T87. The heading the Excluded section carries, and the marker a FLAG card
#: carries. Both are constants for the same reason `PROVISIONAL_LABEL` is: the
#: gate looks for the exact bytes the page shows, so the check cannot drift
#: from the wording by paraphrasing it.
EXCLUDED_HEADING = _t("excluded_heading")
FLAG_MARKER = _t("flag_marker")

#: What an exclusion renders as when it arrived with no wording behind it.
#: Never silently omitted: an exclusion with no reason is the defect this
#: section's gate counts, and hiding it would make the page look correct.
NO_REASON_GIVEN = _t("no_reason_given")

#: The rows a card carries, in the order it shows them. The column the values
#: start at is **derived** from the widest label rather than typed as spaces,
#: because "ubicación" and "location" are not the same width and a card whose
#: alignment was hardcoded in English renders ragged in every other language.
_CARD_ROWS: tuple[str, ...] = ("pay", "hours", "location", "contract", "link", "stack")


def _card_column(language: str | None = None) -> int:
    return max(len(_t(f"card_{row}", language)) + 1 for row in _CARD_ROWS) + 2


def _card_template(language: str | None = None) -> Template:
    column = _card_column(language)
    rows = "\n".join(f"  {_t(f'card_{row}', language) + ':':<{column}}${row}" for row in _CARD_ROWS)
    return Template(f"$marker$title — $company\n{rows}\n\n  $matters\n$outside")


_CARD = _card_template()


#: T95. How an unstated figure is marked, and what it rests on. Two constants
#: because the gate looks for the exact bytes the card shows — the same reason
#: `PROVISIONAL_LABEL` and `FLAG_MARKER` are constants — so a paraphrase cannot
#: drift away from the check.
ESTIMATED_MARKER = _t("estimated_marker")
ESTIMATE_BASIS = _t("estimate_basis")

#: T95. Our machinery, and the plain words that must come first.
#:
#: *"'pasamos a convertir esto en pesos para el ranking' is weird for the user
#: when nothing about ranking or weights has been explained before."* The
#: candidate is describing register, not comprehension: these are real things
#: with real names, and the names are ours rather than theirs. Either the term
#: is introduced before it is used, or it is not used.
#:
#: The value is the introduction that must appear **before** the term's first
#: occurrence. Explaining it afterwards is explaining it to somebody who has
#: already been confused by it, which is what happened.
INTERNAL_TERMS: dict[str, str] = {
    "ranking": _t("term_ranking"),
    "weights": _t("term_weights"),
    "part-worth": _t("term_part_worth"),
    "corpus": _t("term_corpus"),
    "connector": _t("term_connector"),
}

#: Every row a card carries, so a decision does not need a second turn to be
#: made. `link` is in the set deliberately: the candidate called it optional
#: rather than the payload, and an *absent* row reads as "there was nothing to
#: show", which they cannot tell from a card that never had the field.
DECISION_FIELDS: tuple[str, ...] = ("pay", "hours", "location", "contract", "link")


def terms_used_before_introduction(text: str, terms: Mapping[str, str] | None = None) -> list[str]:
    """Which of our words this text uses before saying what they mean.

    A term nobody uses is not a violation — the rule is *introduced or not
    used*, and the second half is often the better answer. Matched
    case-insensitively, because the sentence the candidate quoted back began
    one.
    """
    lowered = text.lower()
    found: list[str] = []
    for term, introduction in (INTERNAL_TERMS if terms is None else terms).items():
        used = lowered.find(term.lower())
        if used < 0:
            continue
        introduced = lowered.find(introduction.lower())
        if introduced < 0 or introduced > used:
            found.append(term)
    return found


def summary_fields_missing(page: str) -> list[str]:
    """Rows a decision needs that this page does not carry."""
    return [field for field in DECISION_FIELDS if f"{field}:" not in page]


def chunks(sequence: Sequence[Any], size: int = DEFAULT_LIMIT) -> list[list[Any]]:
    """`sequence` in groups of at most `size`, losing nothing.

    *"Four ads can be very few. I like that you don't give me long lists, but
    maybe two or three chunks can help better."* The instinct against long
    lists was right and the quantity was not, so the cap belongs to the chunk
    rather than to the turn: every advert the ranking found reaches the
    candidate, a few at a time. What this replaces is `frontier[:limit]` and a
    count of what was dropped.
    """
    if size < 1:
        raise ValueError(f"chunk size must be at least 1; got {size}")
    return [list(sequence[start : start + size]) for start in range(0, len(sequence), size)]


def page_ids(ranking: Mapping[str, Any], limit: int = DEFAULT_LIMIT, offset: int = 0) -> list[str]:
    """The offer ids on one page of `ranking` — the slice `page` renders and nothing else.

    T209: one definition of "what is on screen", used by `page` and by step 9's
    standing lines, so the denominator of "in 3 of the 5 shown" cannot drift from the cards.
    """
    if limit < 0:
        raise ValueError(f"limit must not be negative; got {limit}")
    frontier = list(ranking["pareto"])
    groups = chunks(frontier, limit) if limit else [list(frontier)]
    if not 0 <= offset < max(len(groups), 1):
        raise ValueError(f"offset {offset} is not a group of this ranking")
    return [str(i) for i in groups[offset]] if groups else []


_BIDI_CONTROLS = dict.fromkeys([*range(0x202A, 0x202F), *range(0x2066, 0x206A)])


def one_line(value: str) -> str:
    """A value from outside the tool as one line: control characters removed,
    line breaks and runs of space collapsed to one space."""
    kept = value.translate(_BIDI_CONTROLS)
    return " ".join("".join(" " if unicodedata.category(c) == "Cc" else c for c in kept).split())


def _salary(offer: Offer, language: str | None = None) -> str:
    """§5.2's salary, said as what it is: stated, estimated, or unknown.

    T95. Suppressing an unstated figure to `unknown` honoured T92 — an estimate
    must never read as stated — by throwing the estimate away, and the summary
    is the only place the candidate actually looks. So the figure is shown and
    marked, with the basis beside it: a number the candidate cannot argue with
    is the same failure as a number presented as a fact.

    `unknown` still means what it meant. No figure is no figure, and the
    estimate route must not turn a silent advert into one.
    """
    salary = offer.salary
    if salary is None:
        return _t("unknown", language)
    low, high = salary.min, salary.max
    if low is None and high is None:
        return _t("unknown", language)
    currency = one_line(salary.currency or "")
    # The period is a data value (`year`/`month`), not a label, so it needs a
    # rendering of its own — without one a Spanish card reads "EUR/year". An
    # unrecognised period is shown as it came rather than dropped: a figure
    # whose period is unknown is worse than one whose period is foreign.
    period = ""
    if salary.period:
        key = f"period_{salary.period}"
        period = "/" + (_t(key, language) if key in _CATALOGUE["entries"] else salary.period)
    figures = _t("salary_range_join", language).join(
        f"{value:,.0f}" for value in (low, high) if value is not None
    )
    shown = f"{figures} {currency}{period}".strip()
    if salary.stated:
        return shown
    return f"{shown} {_t('estimated_marker', language)} ({_t('estimate_basis', language)})"


def _location(offer: Offer, language: str | None = None) -> str:
    if offer.location is None:
        return _t("unknown", language)
    raw = (offer.location.raw, offer.location.remote)
    parts = [line for part in raw if part and (line := one_line(part))]
    return " · ".join(parts) if parts else _t("unknown", language)


def _matters(explanation: Mapping[str, Any] | None, language: str | None = None) -> str:
    """The one plain line, with the bad part in it.

    No drivers means nothing priced moved this offer, and saying so is a
    sentence — inventing a reason from a score would be the model-written
    paragraph the template exists to prevent.
    """
    drivers = list(explanation["drivers"]) if explanation else []
    if not drivers:
        return _t("nothing_priced", language)

    best = max(drivers, key=lambda d: d["contribution_eur_month"])
    worst = min(drivers, key=lambda d: d["contribution_eur_month"])
    line = _phrase(best, language)
    if worst is not best and worst["contribution_eur_month"] < 0:
        line += f" — but {_phrase(worst, language)}"
    return line + "."


def _phrase(driver: Mapping[str, Any], language: str | None = None) -> str:
    span = driver["evidence_span"] or f"{driver['dimension']} ({_t('wording_not_kept', language)})"
    # T243: a stated figure is marked as stated, never shown as a measured one.
    marker = f"{_t('stated_marker', language)}: " if driver.get("source") == "stated" else ""
    currency = driver.get("currency")
    unit = f"{f' {currency}' if currency else ''}/{_t('period_month', language)}"
    figure = f"{driver['contribution_eur_month']:+,.0f}{unit}"
    return f'"{one_line(span)}" ({marker}{one_line(figure)})'


def _stack(fit: Mapping[str, Any] | None, language: str | None = None) -> str:
    """T222: the stack row, from the carried fit and never from a model.

    No fit carried reads as "not assessed" and an `unknown` verdict as "names no
    technology" — in words, because a row left out reads as a match (T219 R9).
    """
    if fit is None:
        return _t("stack_not_assessed", language)
    return one_line(summary_line(fit, language=language or SOURCE_LANGUAGE))


def card(
    offer: Offer,
    explanation: Mapping[str, Any] | None = None,
    net: NetEstimate | None = None,
    outside: Sequence[OutsideFinding] = (),
    flagged: bool = False,
    language: str | None = None,
    stack_fit: Mapping[str, Any] | None = None,
    recurring_since: str | None = None,
) -> str:
    """One offer, as the candidate sees it. Pure: same input, same bytes.

    `outside` (T43) is what was learned about the employer that the advert does
    not say. It is a separate block under its own heading, never mixed into the
    bullets or the one line: a fact the employer stated and a fact a review site
    stated are different kinds of claim, and the whole of T43 is that the
    candidate can tell which is which. With nothing found the heading is absent
    rather than empty — "the lookup found nothing" and "no lookup ran" are
    different answers, and an empty heading asserts the first.
    """
    pay = _salary(offer, language)
    if net is not None:
        # The continuation lines up under the value column, which moves with
        # the label widths — see `_card_column`.
        pay = f"{pay}\n{' ' * (_card_column(language) + 2)}{net.label()}"
    text = _card_template(language).substitute(
        # T87/§5.4: a FLAG is "ranked, marked, and the human is the
        # tiebreaker". Ranked was T79's half; marked is this one. The marker
        # sits above the title rather than in a bullet because it qualifies the
        # whole card, and a card that is *not* flagged carries no empty row —
        # "nothing to weigh up" and "this row was left blank" are different
        # claims, the same distinction `_outside_block` draws.
        marker=f"{_t('flag_marker', language)}\n" if flagged else "",
        title=one_line(offer.title or "") or _t("unknown", language),
        company=one_line(offer.company or "") or _t("unknown", language),
        pay=pay,
        # Step 9 asks for these bullets; §5.2's offer has no field for either.
        # See the module docstring — the honest cell is the only one available.
        hours=_t("unknown", language),
        contract=_t("unknown", language),
        location=_location(offer, language),
        # D-17: the store had `url` all along and the card dropped it, so seven
        # offers were shown with nothing to click. Absent renders as `unknown`
        # like every other bullet — a row left out reads as "there was nothing
        # to show", which the candidate cannot tell from a card with no link
        # field at all.
        link=one_line(offer.url or "") or _t("unknown", language),
        stack=_stack(stack_fit, language),
        matters=_matters(explanation, language),
        outside=_outside_block(outside),
    )
    if recurring_since:
        # Shown, never used to hide or demote the offer.
        note = _t("recurring_advert", language).format(month=recurring_since)
        text = f"{text}\n\n  {note}"
    return text


def _outside_block(findings: Sequence[OutsideFinding]) -> str:
    if not findings:
        return ""
    lines = "\n".join(f"    - {one_line(finding.cite())}" for finding in findings)
    # The heading carries the marker once; `cite()` leaves it off each line and
    # keeps the source. `label()` is for anywhere a finding appears alone.
    return f"\n  {NOT_FROM_THE_ADVERT.capitalize()}:\n{lines}\n"


def _excluded_line(
    entry: Mapping[str, Any], by_id: Mapping[str, Offer], language: str | None = None
) -> str:
    """The one line `_excluded_block` renders for a single exclusion.

    Shared with the gate check so both readings agree by construction: a
    check that reformats the entry on its own can drift from what the page
    actually renders and pass on wording nobody wrote.
    """
    offer = by_id.get(str(entry.get("offer_id")))
    title = one_line(offer.title or "") if offer is not None else ""
    name = title or one_line(str(entry.get("offer_id")))
    quote = one_line(entry.get("quote") or "")
    reason = one_line(entry.get("reason") or "") or _t("unknown", language)
    cited = f'"{quote}"' if quote else _t("no_reason_given", language)
    return f"  - {name} ({reason}): {cited}"


def _excluded_block(
    excluded: Sequence[Mapping[str, Any]],
    by_id: Mapping[str, Offer],
    language: str | None = None,
) -> str:
    """The **Excluded** section: what was removed, and the advert's own sentence
    it was removed for.

    Rendered from the reading, never assembled — D-17's lesson for the card
    applies here too, and the `quote` is a verbatim advert span T77 already
    guarantees. Nothing here recomputes a verdict: the page shows what the gate
    decided, and a page that decided for itself would be a second gate nobody
    gated.

    **Never truncated.** The cards are cut to `limit` because the candidate
    wants the best few; the exclusions are the opposite case — the whole reason
    they are shown is that nothing was dropped quietly, so cutting the list
    would reintroduce exactly what the section exists to close. The count is
    stated in the heading as well, so it is read rather than counted.
    """
    if not excluded:
        return ""
    lines = [_excluded_line(entry, by_id, language) for entry in excluded]
    heading = (
        f"{_t('excluded_heading', language)} ({len(excluded)}) "
        f"{_t('excluded_explanation', language)}"
    )
    return "\n".join(["", heading, *lines])


def render(
    ranking: Mapping[str, Any],
    offers: Sequence[Offer],
    *,
    explanations: Mapping[str, Mapping[str, Any]],
    nets: Mapping[str, NetEstimate] | None = None,
    outside: Mapping[str, Sequence[OutsideFinding]] | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    language: str | None = None,
    stack_fit: Mapping[str, Mapping[str, Any]] | None = None,
    recurring: Mapping[str, str] | None = None,
    show: Sequence[str] | None = None,
) -> str:
    """The page: the provisional line when it is true, then a handful of cards.

    `show` is what `presentation_log.partition` left of this page's offers: only
    those get a card. `None` shows the whole page.

    `language` is the candidate's, defaulting to the catalogue's source. A
    language with no fresh translation for a string falls back to the source
    for that string alone — `untranslated(language)` names which, so a session
    can say so once rather than the page apologising in every sentence.

    Raises `KeyError` on a frontier offer nobody supplied. Skipping it would
    render a shorter list than the ranking says it ranked, which is the one
    failure a page of offers must not be able to have quietly.
    """
    if limit < 0:
        # `frontier[:-1]` silently drops the last offer and reports "0 more not
        # shown", which is a page that lies about its own completeness.
        raise ValueError(f"limit must not be negative; got {limit}")
    by_id = {offer.id: offer for offer in offers}
    frontier = list(ranking["pareto"])
    # Checked over the whole frontier, not over the page. Validating only the
    # slice makes the check depend on `limit`: a missing offer at position six
    # of five renders "(1 more not shown.)" and nobody ever finds out. The page
    # is a claim about the ranking, so what has to be complete is the ranking.
    missing = [offer_id for offer_id in frontier if offer_id not in by_id]
    if missing:
        raise KeyError(f"{len(missing)} ranked offer(s) were not supplied: {', '.join(missing)}")
    shown = [i for i in page_ids(ranking, limit, offset) if show is None or i in show]
    remaining = len(frontier) - (offset + 1) * limit if limit else 0
    flagged = set(ranking.get("flagged", ()))
    # T222: the fits ride on the ranking (`rank(..., stack=...)`), so the page
    # reads them from there unless a caller passes its own.
    fits = stack_fit if stack_fit is not None else ranking.get("stack_fit") or {}

    lines: list[str] = []
    if ranking["level"] == "L1":
        lines += [_t("provisional_label", language), ""]
    lines += [
        card(
            by_id[offer_id],
            explanations.get(offer_id),
            (nets or {}).get(offer_id),
            # Keyed by offer, because a finding is about one employer. Without
            # this the block `card` can render is reachable only by calling
            # `card` directly, and the page — the thing the candidate actually
            # reads — could never show what the lookup found.
            (outside or {}).get(offer_id, ()),
            offer_id in flagged,
            language,
            fits.get(offer_id),
            (recurring or {}).get(offer_id),
        )
        for offer_id in shown
    ]
    if remaining > 0:
        # Not "not shown" — that was the page reporting a truncation as if it
        # were the whole answer. The rest exists and is one word away, which is
        # the difference between a short list and a short *first* group.
        further = len(chunks(frontier, limit)) - offset - 1
        lines.append(_t("more_groups", language).format(remaining=remaining, further=further))
    excluded = list(ranking.get("excluded", ()))
    if excluded:
        lines.append(_excluded_block(excluded, by_id, language))
    return "\n".join(lines)


def provisional_rankings_unlabelled(
    renderings: Sequence[tuple[Mapping[str, Any], str]],
) -> int:
    """How many L1 pages were shown without saying they were provisional.

    `startswith`, not `in`. The label is a header — `render` puts it first and
    nowhere else — and a substring search over the whole page passes as soon as
    any card happens to contain the sentence, in a title, an employer name, or
    an evidence span quoted from an advert. That is not far-fetched for a
    sentence about ranking on pay alone, and it would report an unlabelled
    provisional page as labelled, which is the one thing this number is for.
    """
    return sum(
        1
        for ranking, page in renderings
        if ranking["level"] == "L1" and not page.startswith(PROVISIONAL_LABEL)
    )


_FIXTURE_DIMENSIONS = ("commute", "remote")
_FIXTURE_WEIGHTS: dict[str, Any] = {
    "currency": "EUR",
    "part_worths": {
        "commute": {"utility_per_unit": 0.30, "salary_equivalent_per_month": 200.0},
        "remote": {"utility_per_unit": 0.90, "salary_equivalent_per_month": 600.0},
    },
    "negligible": [],
    "separated": False,
    "salary_utility_per_month": 0.0015,
}
# One advert states its pay and where it is; the other states neither. Both
# shapes have to be in the fixture or the measurement never sees a filled bullet
# next to an empty one, and "unknown is shown as unknown" would be measured on a
# page where everything was unknown anyway.
_FIXTURE_OFFERS: tuple[
    tuple[
        str,
        str,
        str,
        str | None,
        float,
        Salary | None,
        Location | None,
        dict[str, float],
        dict[str, str],
    ],
    ...,
] = (
    (
        "Backend engineer",
        "Remota SL",
        "Backend en Python, 100% en remoto, sin oficina.",
        "https://example.invalid/offers/backend",
        3600.0,
        Salary(min=42000.0, max=48000.0, currency="EUR", period="year", stated=True),
        Location(raw="Barcelona", country="ES", remote="full"),
        {"remote": 1.0, "commute": -0.5},
        {"remote": "100% en remoto, sin oficina", "commute": "un dia al mes a Madrid"},
    ),
    (
        "Platform engineer",
        "Presencial SA",
        "Plataforma, presencial en nuestras oficinas de Barcelona.",
        None,
        4200.0,
        None,
        None,
        {"remote": -1.0, "commute": 0.8},
        {"remote": "presencial en nuestras oficinas", "commute": "junto a la estación"},
    ),
)


def _fixture() -> tuple[list[Offer], list[Candidate]]:
    from integral.offers import compute_offer_id

    offers: list[Offer] = []
    candidates: list[Candidate] = []
    for title, company, text, url, monthly, salary, location, scores, spans in _FIXTURE_OFFERS:
        offer = Offer(
            id=compute_offer_id(text),
            source="fixture",
            title=title,
            company=company,
            text=text,
            language="es",
            url=url,
            salary=salary,
            location=location,
        )
        offers.append(offer)
        candidates.append(
            Candidate(
                offer_id=offer.id,
                salary_per_month=monthly,
                pay=point_band(monthly, "EUR"),
                scores=scores,
                unknown=frozenset(n for n in _FIXTURE_DIMENSIONS if n not in scores),
                spans={name: (quote,) for name, quote in spans.items()},
            )
        )
    return offers, candidates


def _page(weights: Mapping[str, Any] | None) -> tuple[dict[str, Any], str]:
    offers, candidates = _fixture()
    ranking = rank(
        candidates,
        dimensions=_FIXTURE_DIMENSIONS,
        revision=ProfileRevision(rows=len(candidates), sha256="0" * 64),
        weights=weights,
        at="2026-08-24T00:00:00Z",
    )
    explanations = explain(ranking, candidates, weights)
    return ranking, render(ranking, offers, explanations=explanations)


def _bullet(page: str, name: str, card_index: int) -> str:
    """The value of one named bullet on the `card_index`-th card of a page."""
    values = [
        line.split(":", 1)[1].strip()
        for line in page.splitlines()
        if line.strip().startswith(f"{name}:")
    ]
    return values[card_index]


def _urls_dropped(limit: int = DEFAULT_LIMIT) -> int:
    """Rendered offers whose stored `url` never reached their own card (D-17).

    Scoped to the offers that actually got a card, and checked against that
    card rather than against the whole page. A dominated or truncated offer has
    no card *by design*, so counting it as a dropped URL would report the
    frontier working as this bug; and a page-wide substring test passes as soon
    as some *other* card carries the same or a longer URL, which is the shape a
    check on a page of near-identical adverts would eventually hit.
    """
    offers, candidates = _fixture()
    ranking, _ = _page(_FIXTURE_WEIGHTS)
    by_id = {offer.id: offer for offer in offers}
    explanations = explain(ranking, candidates, _FIXTURE_WEIGHTS)

    dropped = 0
    for offer_id in ranking["pareto"][:limit]:
        offer = by_id[offer_id]
        if offer.url and offer.url not in card(offer, explanations.get(offer_id)):
            dropped += 1
    return dropped


def measure() -> dict[str, Any]:
    """The gate's number, and proof it can rise."""
    provisional, provisional_page = _page(None)
    weighted, weighted_page = _page(_FIXTURE_WEIGHTS)
    unlabelled = provisional_rankings_unlabelled(
        [(provisional, provisional_page), (weighted, weighted_page)]
    )

    # Strip the label off the L1 page. If the count does not rise, it is not
    # reading the page at all and a zero certifies the fixture, not the code.
    planted = provisional_rankings_unlabelled(
        [(provisional, provisional_page.replace(PROVISIONAL_LABEL, ""))]
    )

    return {
        "provisional_rankings_unlabelled": unlabelled,
        "unlabelled_detected_when_planted": planted,
        "rankings_rendered": 2,
        "provisional_rankings": 1,
        "renders_are_deterministic": int(_page(None)[1] == provisional_page),
        # Named per field, not `UNKNOWN in page`. `hours` and `contract` are
        # unconditionally unknown (§5.2 has no field for either), so a page-wide
        # search for the word is true no matter what the salary and location
        # cells do — and the property would keep passing while exactly the
        # fields it is about stopped rendering. So each bullet is read off its
        # own line, on the advert that states it and the one that does not.
        "stated_bullets_render_their_value": int(
            _bullet(weighted_page, "pay", 0) == "42,000 to 48,000 EUR/year"
            and _bullet(weighted_page, "location", 0) == "Barcelona · full"
        ),
        "unstated_bullets_render_unknown": int(
            _bullet(weighted_page, "pay", 1) == UNKNOWN
            and _bullet(weighted_page, "location", 1) == UNKNOWN
        ),
        # D-17 was invisible because nothing counted it. What is counted is the
        # defect itself — a record that *has* a URL whose card does not show it —
        # not the offers that genuinely have none. An advert with no link is a
        # gap in the source; a link the store held and the card dropped is this
        # bug, and only the second is something this module can commit.
        "ranked_offers_without_a_url": _urls_dropped(),
        "offers_with_no_url_in_the_store": sum(1 for offer in _fixture()[0] if not offer.url),
    }


# ---------------------------------------------------------------------------
# T87 — the Excluded section, measured on the page the candidate reads


#: T87's own fixture, deliberately separate from T44's. Four adverts: two state
#: a hard bar the candidate cannot meet, one states a soft preference, one
#: states nothing. Every `quote` below is a verbatim slice of the `text` beside
#: it, and `measure_exclusions_shown` asserts that rather than trusting it — a
#: section whose whole claim is "these are the advert's own words" cannot be
#: measured against wording invented for the measurement.
_T87_FIXTURE: tuple[tuple[str, str, str, str, str, str | None, str | None], ...] = (
    (
        "Backend engineer",
        "Alemana GmbH",
        "Backend en Python, 100% en remoto. Applicants must hold German citizenship.",
        "https://example.invalid/offers/backend",
        "FAIL",
        "citizenship",
        "must hold German citizenship",
    ),
    (
        "SRE",
        "Clearance Ltd",
        "SRE para infraestructura crítica. Must hold an active TS/SCI clearance.",
        "https://example.invalid/offers/sre",
        "FAIL",
        "clearance",
        "Must hold an active TS/SCI clearance",
    ),
    (
        "Platform engineer",
        "Segura SL",
        "Plataforma en Barcelona. An active security clearance is a plus.",
        "https://example.invalid/offers/platform",
        "FLAG",
        "clearance",
        "An active security clearance is a plus",
    ),
    (
        "Data engineer",
        "Abierta SA",
        "Datos en remoto. Sin requisitos de nacionalidad ni de permiso.",
        "https://example.invalid/offers/data",
        "PASS",
        None,
        None,
    ),
)


def _t87_fixture() -> tuple[list[Offer], list[Candidate], list[Reading]]:
    from integral.offers import compute_offer_id

    offers: list[Offer] = []
    candidates: list[Candidate] = []
    readings: list[Reading] = []
    for index, (title, company, text, url, verdict, reason, quote) in enumerate(_T87_FIXTURE):
        offer_id = compute_offer_id(text)
        offers.append(
            Offer(
                id=offer_id,
                source="fixture",
                url=url,
                title=title,
                company=company,
                text=text,
                language="es",
                salary=Salary(
                    min=36000.0 + 1000 * index, max=None, currency="EUR", period="year", stated=True
                ),
                location=Location(raw="Barcelona", country="ES", remote="full"),
            )
        )
        candidates.append(
            Candidate(
                offer_id=offer_id,
                salary_per_month=3000.0 + 100 * index,
                pay=point_band(3000.0 + 100 * index, "EUR"),
                scores={"remote": 1.0 - 0.2 * index, "commute": -0.1 * index},
            )
        )
        readings.append(
            Reading(
                offer_id=offer_id,
                verdict=verdict,  # type: ignore[arg-type]
                reason=reason,  # type: ignore[arg-type]
                quote=quote,
                requirements=(),
            )
        )
    return offers, candidates, readings


def _t87_page(limit: int = DEFAULT_LIMIT) -> tuple[dict[str, Any], str]:
    offers, candidates, readings = _t87_fixture()
    ranking = rank(
        candidates,
        dimensions=("commute", "remote"),
        revision=ProfileRevision(rows=len(candidates), sha256="0" * 64),
        weights=_FIXTURE_WEIGHTS,
        at="2026-08-27T00:00:00Z",
        readings=readings,
    )
    return ranking, render(
        ranking, offers, explanations=explain(ranking, candidates, _FIXTURE_WEIGHTS), limit=limit
    )


def excluded_offers_missing_from_the_page(
    renderings: Sequence[tuple[Mapping[str, Any], str, Mapping[str, Offer]]],
) -> int:
    """Exclusions the ranking made that the page did not show, with wording.

    An exclusion counts as shown only when its **complete rendered line**
    appears on the page — name, reason, and the verbatim quote together, not
    the quote searched for on its own. A page-wide substring check on the
    quote alone can pass with the entry never rendered: two exclusions that
    happen to share a quote would let one line satisfy both, and a check
    that only asks whether the offer id or heading is present would pass a
    section that listed what was removed and not why. A verdict the
    candidate cannot trace to a sentence in the advert is one they cannot
    dispute.

    **Counted by occurrence, not by membership.** Two exclusions can render
    the *identical* line — same name, same reason, same quote — and `in`
    only asks whether the line appears at all, so one rendered copy would
    satisfy both entries and a dropped second exclusion would go uncounted.
    `page.count(line)` against how many entries expect that exact line is
    what a second, third, or further duplicate is actually checked against.
    """
    missing = 0
    for ranking, page, by_id in renderings:
        expected_lines: Counter[str] = Counter()
        for entry in ranking.get("excluded", ()):
            if not (entry.get("quote") or "").strip():
                missing += 1
                continue
            expected_lines[_excluded_line(entry, by_id)] += 1
        for line, expected in expected_lines.items():
            shown = page.count(line)
            if shown < expected:
                missing += expected - shown
    return missing


def _unmeasured_exclusions(reason: str) -> dict[str, Any]:
    return {
        "excluded_offers_missing_from_the_page": -1,
        "excluded_offers_missing_from_the_page_evaluated": 0,
        "gate_status": "unmeasured",
        "reason": reason,
    }


def measure_exclusions_shown() -> dict[str, Any]:
    """T87's numbers: exclusions rendered with their wording, and proof the
    count can rise."""
    offers, candidates, readings = _t87_fixture()
    text_by_id = {offer.id: offer.text for offer in offers}
    for reading in readings:
        if reading.quote is not None and reading.quote not in text_by_id[reading.offer_id]:
            # The fixture, not the code, would be the thing at fault — and a
            # gate that measured invented wording would certify nothing.
            raise ValueError(f"fixture quote is not a span of its advert: {reading.quote!r}")

    ranking, page = _t87_page()
    excluded = list(ranking["excluded"])
    if not excluded:
        return _unmeasured_exclusions("the ranking excluded nothing, so the section showed nothing")

    by_id = {offer.id: offer for offer in offers}
    missing = excluded_offers_missing_from_the_page([(ranking, page, by_id)])
    # Take the section off the page. If the count does not rise, it is not
    # reading the page and a zero certifies the fixture rather than the code.
    stripped = page.split(f"\n{EXCLUDED_HEADING} (")[0]
    planted = excluded_offers_missing_from_the_page([(ranking, stripped, by_id)])

    flagged = list(ranking["flagged"])
    carded = [offer_id for offer_id in ranking["pareto"][:DEFAULT_LIMIT]]
    # Same explanations `_t87_page` fed to `render` — `explain` is pure, so
    # recomputing it here reproduces the exact card text rather than
    # approximating it.
    explanations = explain(ranking, candidates, _FIXTURE_WEIGHTS)
    stated_match = re.search(rf"{re.escape(EXCLUDED_HEADING)} \((\d+)\)", page)
    return {
        "excluded_offers_missing_from_the_page": missing,
        "excluded_offers_missing_from_the_page_evaluated": len(excluded),
        "missing_detected_when_the_section_is_removed": int(planted > missing),
        # The heading states the number rather than leaving it to be counted,
        # and the section is never cut to `limit` — D-18's rule is that the
        # withheld count is reported, and a truncated list under a correct
        # count is the same silence with a number on top. Read literally off
        # the page, not asserted as a match, so a wrong number shows itself
        # as a wrong number rather than as a passing boolean.
        "excluded_count_stated_on_the_page": int(stated_match.group(1)) if stated_match else -1,
        "excluded_offers_carded": sum(
            1
            for entry in excluded
            if (url := next((o.url for o in offers if o.id == entry["offer_id"]), None))
            and url in page
        ),
        # §5.4's other half: a FLAG is ranked *and* marked. Checked by
        # re-rendering each flagged offer's own card with its marker set and
        # requiring that exact card in the page, not by asking whether the
        # marker appears anywhere on it — a page-wide search is satisfied by
        # one marker no matter how many flagged offers there are.
        "flagged_offers_marked": sum(
            1
            for offer_id in flagged
            if offer_id in carded
            and card(by_id[offer_id], explanations.get(offer_id), None, (), flagged=True) in page
        ),
        "flagged_offers_evaluated": len(flagged),
        "gate_status": "measured",
        "excluded": excluded,
    }


def write_exclusion_evidence(evidence: Path = DEFAULT_T87_EVIDENCE_PATH) -> dict[str, Any]:
    measured = measure_exclusions_shown()
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return measured


DEFAULT_T95_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T95.json"


def offer_with_salary(amount: float | None, *, stated: bool) -> Offer:
    """One offer carrying just enough to render a pay row — for the checks
    about how a figure is said, which need nothing else about the advert."""
    from integral.offers import compute_offer_id

    text = "Una oferta de ejemplo para comprobar cómo se dice el salario."
    return Offer(
        id=compute_offer_id(text),
        source="fixture",
        title="Data engineer",
        company="Ejemplo SL",
        salary=(
            None
            if amount is None and not stated
            else Salary(min=amount, currency="EUR", period="year", stated=stated)
        ),
        text=text,
    )


def pages_for_the_fixture(limit: int = DEFAULT_LIMIT) -> list[str]:
    """Every group of the module's own fixture ranking, rendered.

    The register and field-set checks run over this rather than over a string
    written for them: a page assembled by the test is a page nobody ships, and
    the leak the candidate reported was in `PROVISIONAL_LABEL` — real text, on
    the real page, that no check was reading.
    """
    offers, candidates = _fixture()
    ranking = rank(
        candidates,
        dimensions=_FIXTURE_DIMENSIONS,
        revision=ProfileRevision(rows=len(candidates), sha256="0" * 64),
        weights=None,
        at="2026-08-24T00:00:00Z",
    )
    explanations = explain(ranking, candidates, None)
    groups = chunks(list(ranking["pareto"]), limit) or [[]]
    return [
        render(ranking, offers, explanations=explanations, limit=limit, offset=index)
        for index in range(len(groups))
    ]


def measure_register(
    pages: Sequence[str] | None = None,
    terms: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """T95's gate: `internal_terms_used_before_introduction`.

    The denominator is pages read times terms looked for, because a rule over
    an empty vocabulary is a rule over nothing and so is a rule over no text.
    Both can be empty independently, which is why both are counted.
    """
    read = list(pages_for_the_fixture() if pages is None else pages)
    vocabulary = INTERNAL_TERMS if terms is None else terms
    leaks = [
        f"page {index}: {term} used before it is introduced"
        for index, page in enumerate(read)
        for term in terms_used_before_introduction(page, vocabulary)
    ]
    incomplete = [
        f"page {index}: no {field} row — a decision needs it"
        for index, page in enumerate(read)
        for field in summary_fields_missing(page)
    ]
    checked = len(read) * len(vocabulary)
    return {
        "internal_terms_used_before_introduction": len(leaks),
        # Both names, as every gate in this increment carries.
        "internal_terms_used_before_introduction_evaluated": checked,
        "pages_read": len(read),
        "terms_checked": len(vocabulary),
        "gate_status": "measured" if checked else "unmeasured",
        "summary_fields_missing": incomplete,
        "leaks": leaks,
    }


def write_register_evidence(evidence: Path = DEFAULT_T95_EVIDENCE_PATH) -> dict[str, Any]:
    """Measure and record `status/evidence/T95.json`."""
    measured = measure_register()
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return measured


def write_evidence(evidence: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    measured = measure()
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return measured


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Measure T44's ranking presentation.")
    parser.add_argument("evidence", nargs="?", default=str(DEFAULT_EVIDENCE_PATH), type=Path)
    args = parser.parse_args(argv)
    measured = write_evidence(args.evidence)

    print(f"provisional_rankings_unlabelled: {measured['provisional_rankings_unlabelled']} (== 0)")
    if measured["provisional_rankings_unlabelled"] != 0:
        return 1
    if not measured["unlabelled_detected_when_planted"]:
        print("the count did not rise when the label was removed", file=sys.stderr)
        return 1
    if not measured["renders_are_deterministic"]:
        print("rendering the same ranking twice produced different bytes", file=sys.stderr)
        return 1
    if not measured["stated_bullets_render_their_value"]:
        print("a bullet the advert states is no longer showing what it says", file=sys.stderr)
        return 1
    if not measured["unstated_bullets_render_unknown"]:
        print(
            "a bullet the advert does not state is no longer showing `unknown` — "
            "an advert silent on it is not an advert promising anything about it",
            file=sys.stderr,
        )
        return 1

    # T95 rides beside them both: register is a property of the page these
    # gates already render, so it is read from the same walk rather than from
    # a second fixture nobody ships.
    register = write_register_evidence(args.evidence.parent / "T95.json")
    for leak in register["leaks"]:
        print(leak, file=sys.stderr)
    for gap in register["summary_fields_missing"]:
        print(gap, file=sys.stderr)
    if register["internal_terms_used_before_introduction"] or register["summary_fields_missing"]:
        return 1
    if register["gate_status"] != "measured":
        print(
            "internal_terms_used_before_introduction: UNMEASURED — no page or no "
            "vocabulary was read. Not a pass and not a fail.",
            file=sys.stderr,
        )
        return 3

    # T87 rides beside T44 rather than replacing it — one module, two gates,
    # two evidence files.
    shown = write_exclusion_evidence(args.evidence.parent / "T87.json")
    print(
        "excluded_offers_missing_from_the_page: "
        f"{shown['excluded_offers_missing_from_the_page']} (== 0)"
    )
    if shown["gate_status"] != "measured":
        print(f"T87 cannot be scored: {shown['reason']}", file=sys.stderr)
        return 1
    if shown["excluded_offers_missing_from_the_page"] != 0:
        return 1
    if not shown["missing_detected_when_the_section_is_removed"]:
        print("the count did not rise when the Excluded section was removed", file=sys.stderr)
        return 1
    if not shown["excluded_count_stated_on_the_page"]:
        print("the page did not state how many offers were excluded", file=sys.stderr)
        return 1
    if shown["excluded_offers_carded"]:
        print(
            "an excluded offer was rendered as a card the candidate might apply for",
            file=sys.stderr,
        )
        return 1
    if shown["flagged_offers_marked"] != shown["flagged_offers_evaluated"]:
        print("a flagged offer was carded without its marker", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv[1:]))
