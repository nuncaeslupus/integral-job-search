"""Normalised offer schema, and the manual-paste connector (T11).

Specification §5.2 fixes one shape every connector must emit "regardless of
source" — a portal scraper and a candidate pasting an advert both produce the
same `Offer`. This module is that shape, plus the one connector that needs no
network and no ToS to operate: the candidate pastes an advert's text and it
becomes a schema-valid offer. §6's risk table calls it out explicitly — "One
connector in v1 plus a manual-paste path that is always available" — because a
cloud session cannot reach any job board (403 at the egress proxy, confirmed
2026-08-15) and a live connector's ToS can change or block at any time; the
manual path is the one thing that keeps working regardless.

Four decisions drawn straight from the spec, each protecting something a later
stage depends on:

* **`text` is verbatim, byte-for-byte.** §5.2: "extraction evidence spans are
  offsets into it, and a summary would invalidate every span." The same reason
  `harness.py` guards offsets with `roundtrip_loss` — a connector that trims
  trailing whitespace or collapses blank lines is indistinguishable, later, from
  one that silently shifted every span T15 will ever compute against this ad.
  So `connect_manual` never touches the string it is given except to check it
  is not blank.

* **A connector may not invent fields (§5.2).** The manual-paste connector has
  no structured `location`, `salary`, `title` or `company` unless the candidate
  supplies them alongside the paste — there is no HTML to parse and no API
  response to read. Every one of those stays `None` (absent) rather than being
  guessed from the ad text; that guessing is extraction's job (T15, over the
  committed dimension model), not a connector's.

* **`id` is content-derived, not random or clock-based.** Dedup (T13) and
  tombstones (S5, §7.4) both key on offer identity across sources, and neither
  works if two connections of the same paste mint two different ids. The id is
  `sha256:<hex of the verbatim text>` — deliberately *not* the same computation
  as §7.4's tombstone `text_sha256`, which hashes *normalised* text (chrome and
  volatile stamps stripped, whitespace collapsed, lowercased) so that
  differently-formatted re-scrapes of the same listing still tombstone
  together. This module does none of that normalisation — S5 owns it, and
  layering it in here would mean two hashing rules disagreeing about what
  "the same ad" means. What this id buys is narrower and unconditional: paste
  the identical text twice, byte for byte, and it is unconditionally the same
  offer, from any source, forever. Near-duplicate text across differently
  formatted re-postings is T13's `dedup_precision` problem, not this one's.

* **Unknown is a value, not a shrug.** `language` is only ever set to what the
  candidate (or a future connector) states explicitly; nothing here guesses it
  from the pasted words. A guess that turns out wrong is worse than an honest
  `None`, because a wrong `es` looks exactly as confident as a correct one to
  every downstream reader.

`status` is shaped but not driven: spec-v2-process §7.1 defines seven statuses
and the transitions between them, and that state machine belongs to S5, not
here. A connector only ever produces a freshly-seen offer, so the only value
this module ever assigns is `"new"`; the field exists so S5 does not have to
widen this schema (a breaking migration, §5.7) to add what §7.1 already
specifies.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator

from integral.advert_link import advert_url
from integral.dimensions import Language
from integral.identity import IdentityError, ProfileStore, file_safe, id_from_name

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T11.json"

# spec-v2-process §7.1. Only "new" is ever assigned by a connector; the other
# six exist so the field does not need widening when S5 lands the transitions.
OfferStatus = Literal[
    "new", "screened_out", "shortlisted", "applied", "rejected", "expired", "archived"
]

# The id format is asserted, not just documented — a malformed id passing
# `Offer.model_validate` silently is exactly the kind of schema hole
# `offer_schema_violations` exists to catch.
_OFFER_ID_PATTERN = r"^sha256:[0-9a-f]{64}$"


class OfferError(Exception):
    """A paste, or a stored record, does not fit the offer contract."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Location(Strict):
    """§5.2's `location` object. All fields optional — a connector with no
    structured location data leaves the whole thing `None` rather than filling
    this in with guesses (see the module docstring's second point)."""

    raw: str | None = None
    country: str | None = None
    # Free text, not a Literal: different connectors will describe remote work
    # in different vocabularies (T32's declarative format may standardise one),
    # and constraining it here would mean a future connector's honest value
    # gets coerced into the nearest guess or refused outright.
    remote: str | None = None


#: T170. A board states a pay period in its own words — Lever's
#: `per-year-salary`, Himalayas' `annual`, schema.org's `MONTH` — and before
#: this type existed `period` accepted any string, so `bulk_filter`'s
#: `offer.salary.period == floor.period` compared a candidate's `year`/`month`
#: floor against words no connector ever wrote, and the floor dropped nothing:
#: fail-open (#454). Closing the type is what makes that comparison possible —
#: `salary_period.normalize_period` is the one place every board's word is
#: mapped onto a member of this `Literal`, and nothing else may construct a
#: `Salary` with a period outside it. `typing.get_args(SalaryPeriod)` is the
#: vocabulary itself, read rather than restated, everywhere a floor, a
#: catalogue or a test needs to know its members.
SalaryPeriod = Literal["year", "month", "week", "day", "hour"]


class Salary(Strict):
    """§5.2's `salary` object.

    `stated` has no default on purpose. §5.2: "`salary.stated` distinguishes
    absent from zero — a distinction the whole 'best salary' facet depends on
    in markets where ads routinely omit pay." A default would let a caller
    populate `min`/`max` without ever deciding whether the ad actually said so
    — silently turning "we estimated this" into "the employer stated this".
    Forcing the caller to write `stated=` every time is what keeps that
    decision visible at every call site instead of buried in a default.

    `period` is `SalaryPeriod | None`, not a bare string (T170): a period
    stated in a board's own words is normalised to this vocabulary before it
    ever reaches a `Salary`, or it is not stated at all — see
    `salary_period.normalize_period`. Pydantic enforces this at every
    construction site, connectors included, which is what stops a new
    connector from reintroducing a raw board label by forgetting to call it.
    """

    min: float | None = None
    max: float | None = None
    currency: str | None = None
    period: SalaryPeriod | None = None
    stated: bool


#: `language_requirement.applies_to` — spec §5.1. `"role"` is a bar stated for
#: *this* position; `"company"` is a blanket statement about the employer
#: ("our working language is English") that says nothing about whether this
#: particular role needs it. Only `"role"` may ever gate a candidate — the
#: same distinction `eligibility.py`'s `COMPANY_WIDE_WELCOME_RE` draws for
#: citizenship and permits, applied here to language.
LanguageApplication = Literal["role", "company"]


class LanguageRequirement(Strict):
    """spec §5.1's `language_requirement` — a hard field the eligibility gate
    (`eligibility.py`) reads, and `rank.py`/`scoring.py` must never see (§5.3):
    a preference weight cancelling a legal or linguistic bar would be
    invisible in any output either layer produces, which is why the boundary
    is a test rather than a comment (T78).

    `language` is the language **the role** demands — deliberately not the
    same thing as `Offer.language`, which only records what the advert
    happens to be written in. A Catalan advert for a role that needs only
    Spanish still requires Spanish; reading `Offer.language` here would be
    exactly that mistake.

    `quote` is a verbatim span of `Offer.text`, on the same terms as
    `Candidate.spans` and `eligibility.Requirement.quote`: nothing sourced
    outside the advert may appear here.
    """

    language: str = Field(min_length=1)
    level_stated: str | None = None
    quote: str = Field(min_length=1)
    applies_to: LanguageApplication


#: Where an offer's `source` stands relative to the employer (T75, T172).
SourceKind = Literal["employer", "aggregator"]

#: What a stored record is (T255). `advert` is a vacancy somebody published;
#: `open_application` is a CV sent to an employer with no advert at all. The
#: second has no text to compare, no page to check and nothing to rank, so
#: liveness, deduplication, ranking and the ruled-out-before check each ask
#: `is_advert` (one predicate, not four spellings) before treating it as one.
OfferKind = Literal["advert", "open_application"]
ADVERT: OfferKind = "advert"


def is_advert(record: Offer | Mapping[str, Any]) -> bool:
    """Whether `record` (an `Offer`, or its raw stored JSON) is a vacancy.

    Anything but the exact word `advert` is not: a record of a kind this code
    does not know must not be treated as a vacancy, since that is the defect T255
    exists to count. A stored record with no `kind` predates T255 and is one."""
    kind = record.kind if isinstance(record, Offer) else record.get("kind", ADVERT)
    return kind == ADVERT


class Offer(Strict):
    """§5.2's normalised offer — the shape every connector emits.

    `extra="forbid"` is the mechanical form of "a connector may not invent
    fields": a connector that tries to smuggle an extra key past this model —
    a scraped `recruiter_note`, a portal's internal `ad_score` — gets a
    `ValidationError`, not a silently-accepted extra field nobody downstream
    was told to expect.
    """

    id: str = Field(pattern=_OFFER_ID_PATTERN)
    source: str = Field(min_length=1)
    # T172. What the connector that read this offer declares in `connector.yaml`
    # (`connectors.source_kind_of`), never inferred from its URL. `None` means
    # nothing declared it, never "aggregator". Additive, never backfilled.
    source_kind: SourceKind | None = None
    source_ref: str | None = None
    url: str | None = None
    fetched_at: str | None = None
    title: str | None = None
    company: str | None = None
    location: Location | None = None
    salary: Salary | None = None
    language: Language | None = None
    text: str
    expires_at: str | None = None
    # Additive, optional, never backfilled (§5.1) — T78's hard field. Absent
    # means the advert stated no role-level language requirement, not that
    # one was checked for and cleared; see `LanguageRequirement`'s docstring
    # for why this is never `Offer.language`.
    language_requirement: LanguageRequirement | None = None
    # T13 fills this in; a freshly connected offer is never a duplicate of
    # anything until dedup has looked at it.
    duplicate_of: str | None = None
    status: OfferStatus = "new"
    # T255. Declared, never inferred from an empty text or a `source` string.
    kind: OfferKind = "advert"
    # T255. An open application's form questions, in the form's order; an advert has none.
    # Declared last and validated by default: the check below reads the fields before it,
    # and, being a field error rather than a model one, it is reported next to any other
    # field fault (`salary_period_backfill` repairs only a record whose sole fault is one).
    form_questions: list[str] = Field(default_factory=list, validate_default=True)

    @field_validator("form_questions")
    @classmethod
    def _text_matches_kind(cls, questions: list[str], info: ValidationInfo) -> list[str]:
        # `Field(min_length=1)` would accept "   " — three characters, zero
        # content. A whitespace-only paste is refused for the same reason an
        # empty one is: there is nothing here for extraction to find evidence
        # spans in, so storing it would produce an offer nothing downstream
        # can do anything with.
        data = info.data
        kind, text = data.get("kind"), data.get("text", "")
        company, url = data.get("company"), data.get("url")
        if kind == "advert":
            if not text.strip():
                raise ValueError("offer text must not be blank")
            if questions:
                raise ValueError("an advert has no form questions")
        else:
            if text:
                raise ValueError("an open application carries no advert text")
            for field in ("title", "expires_at", "duplicate_of"):
                if data.get(field) is not None:
                    raise ValueError(f"an open application has no {field}: there is no advert")
            if any(not q.strip() for q in questions):
                raise ValueError("a form question must not be blank")
            if not names_an_employer(company) or not (url or "").strip():
                raise ValueError("an open application names its employer and where it is sent")
        return questions


def names_an_employer(company: str | None) -> bool:
    """Whether `company` names anyone (T236).

    `None`, `""` and whitespace all answer no. One definition, because an
    offer built with no employer is stored and presented like any other and
    every decision keyed on the employer must agree on what "no employer"
    is: a blank string compared to a blank string is equal, and that equality
    is not a match. Any employer-keyed comparison asks this first.
    """
    text = unicodedata.normalize("NFKC", company or "")
    return any(not c.isspace() and unicodedata.category(c) != "Cf" for c in text)


def compute_offer_id(text: str) -> str:
    """Content-address an offer by its verbatim text alone.

    Deliberately *only* the text — not source, not title, not url. Two
    connectors that both see the exact same wording are seeing the same ad,
    and giving them the same id is what lets T13/S5 recognise that without
    either one knowing the other exists. Hashing in anything connector-specific
    would mean the same paste, re-submitted through a different path, mints a
    second offer — precisely the duplication tombstones (§7.4) exist to
    prevent.

    The same text is not always the same vacancy (#1118): `lifecycle.collect_offer`
    compares the postings, and stores a second one under `posting_offer_id`.
    """
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def posting_offer_id(offer: Offer) -> str:
    """The id of a posting whose text is already another vacancy's (#1118).

    Only `lifecycle.collect_offer` assigns it, and only when `compute_offer_id`
    is taken by a different posting, so every id stored before this existed is
    still the id its offer has. It hashes the text with the fields that name the
    posting, all of them on the stored record, so it can be checked from that."""
    where = offer.location.raw if offer.location else None
    named = [offer.source, offer.source_ref, offer.url, offer.title, offer.company, where]
    return compute_offer_id(f"{json.dumps(named, ensure_ascii=False)}\n{offer.text}")


def id_matches_text(offer: Offer) -> bool:
    """Whether `offer.id` was computed from the text the offer carries."""
    return offer.id in (compute_offer_id(offer.text), posting_offer_id(offer))


#: What an application form's field list looks like when it was typed in as an
#: advert (T255 N6, #793): a few lines, each a short label or question, none of
#: them prose. An advert has sentences; a form has "Name", "Why us?", "CV upload".
_FORM_LINES_MAX = 12
_FORM_LINE_WORDS_MAX = 8
_FORM_TEXT_MAX = 300
_SENTENCE_STOP = re.compile(r"[.!;](\s|$)")


def is_hand_written_open_application(record: Offer | Mapping[str, Any]) -> bool:
    """Whether `record` looks like a CV-to-an-employer typed in as an ordinary advert
    (a suspicion for reporting, never a reason to refuse a paste).

    The rule is about the record, never one title: an advert-kind record from the
    paste door (`source: manual`) that names an employer and a destination url
    (what an open application needs) and whose whole text is a short list of
    form-field labels. A record built by `open_application` has `kind` declared
    and is not one; neither is an advert with any sentence in its text."""
    data: Mapping[str, Any] = record.model_dump() if isinstance(record, Offer) else record
    get = data.get
    if not is_advert(record) or get("source") != "manual":
        return False
    if not (str(get("company") or "").strip() and str(get("url") or "").strip()):
        return False
    text = str(get("text") or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or len(lines) > _FORM_LINES_MAX or len(text) > _FORM_TEXT_MAX:
        return False
    return all(
        len(line.split()) <= _FORM_LINE_WORDS_MAX and not _SENTENCE_STOP.search(line)
        for line in lines
    )


def hand_written_open_applications(store: ProfileStore) -> list[str]:
    """Ids of stored records of that shape: they are still ranked, liveness-checked
    and deduplicated as vacancies until re-recorded with `open_application`."""
    directory = store.path("offers")
    found: list[str] = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            if path.name.startswith("_"):
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                continue
            if isinstance(raw, dict) and is_hand_written_open_application(raw):
                found.append(path.stem)
    return found


def connect_manual(
    text: str,
    *,
    source_ref: str | None = None,
    url: str | None = None,
    fetched_at: str | None = None,
    title: str | None = None,
    company: str | None = None,
    language: Language | None = None,
    location: Location | None = None,
    salary: Salary | None = None,
    expires_at: str | None = None,
) -> Offer:
    """Turn a candidate's pasted advert into a schema-valid `Offer`.

    `text` is stored exactly as given — see the module docstring's first
    point. Every other parameter defaults to `None` and stays `None` unless the
    caller supplies it explicitly: this function has no way to see a job
    board's structured fields, so it never invents them (§5.2). Raises
    `OfferError` on a blank paste, because storing an empty offer would hand
    every later stage a record with nothing to extract from — a loader raises
    when what it's given cannot become the thing it promises.

    It never refuses on the shape of the text: a short real advert can look like
    a form's field list. `hand_written_open_applications` reports suspect stored
    records instead; it does not block.
    """
    if not text.strip():
        raise OfferError("pasted text is empty or whitespace-only — nothing to connect")
    try:
        return Offer(
            id=compute_offer_id(text),
            source="manual",
            source_ref=source_ref,
            url=advert_url([url]),  # T252
            fetched_at=fetched_at,
            title=title,
            company=company,
            location=location,
            salary=salary,
            language=language,
            text=text,
            expires_at=expires_at,
        )
    except ValidationError as exc:  # pragma: no cover - defensive; see tests
        raise OfferError(f"pasted text did not produce a valid offer: {exc}") from exc


def open_application(
    company: str,
    url: str,
    form_questions: list[str] | None = None,
    *,
    fetched_at: str | None = None,
) -> Offer:
    """T255. The record of a CV sent to `company` through `url` with no advert behind it.

    The one supported way to make one: `kind` is declared, `text` is empty, the
    form's questions are kept as they are asked, and the id hashes employer and
    destination (there is no text to address it by). Nothing here is an advert,
    so nothing downstream may treat it as one (`is_advert`)."""
    name = " ".join(company.split())
    where = url.strip()
    try:
        return Offer(
            id=compute_offer_id(f"open application\n{name.casefold()}\n{where}"),
            source="open_application",
            url=where,
            fetched_at=fetched_at,
            company=name,
            text="",
            kind="open_application",
            form_questions=[q.strip() for q in form_questions or [] if q.strip()],
        )
    except ValidationError as exc:
        raise OfferError(f"not an open application: {exc}") from exc


def save_offer(store: ProfileStore, offer: Offer) -> Path:
    """Write `offer` at `offers/<id>.json`, where `step_runtime`'s `offers`
    detector (`has_any_under("offers")`) looks for it.

    T230 write guard: the record is re-validated from its own dump before it
    touches disk. `Offer` is a frozen pydantic model, but `model_construct`
    skips validation, and a stored `salary.period` of `YEAR` is exactly what
    that route would write — 68 such records were found unloadable. Refusing
    here keeps the read-path leniency below from being the only thing between
    a variant spelling and the disk."""
    try:
        Offer.model_validate(offer.model_dump(mode="json"))
    except ValidationError as exc:
        raise OfferError(f"refusing to store offer {offer.id!r}: {exc}") from exc
    return store.write_json(offer.model_dump(mode="json"), "offers", f"{offer.id}.json")


def canonical_period(raw: object) -> str | None:
    """A stored `salary.period` spelling mapped to a `SalaryPeriod` member, or
    `None` when it has no mapping. Never guesses: `None` means the caller must
    refuse the record, not drop the period.

    One vocabulary (T230 F1): this delegates to `salary_period.normalize_period`,
    the table T170 made the only mapping from a board's word to a member, and
    which the backfill migration also uses. A second table here would let a
    spelling load on read yet have its salary dropped by the migration (or the
    reverse). The import is lazy because `salary_period` imports this module."""
    if not isinstance(raw, str):
        return None
    from integral.salary_period import normalize_period

    return normalize_period(raw)


def _normalise_stored_period(raw: Any, name: str) -> Any:
    """Read-path only: map a variant `salary.period` spelling, or refuse."""
    if not isinstance(raw, dict):
        return raw
    salary = raw.get("salary")
    if not isinstance(salary, dict) or salary.get("period") is None:
        return raw
    period = salary["period"]
    if period in get_args(SalaryPeriod):
        return raw
    canonical = canonical_period(period)
    if canonical is None:
        raise OfferError(
            f"{name} has unmappable salary.period {period!r}: not a SalaryPeriod spelling"
        )
    return {**raw, "salary": {**salary, "period": canonical}}


def load_offer(store: ProfileStore, offer_id: str) -> Offer:
    """Read one offer back from a candidate's tree, raising `OfferError` on
    anything that does not fit — a missing file, a hand-edited record that no
    longer validates. A variant `salary.period` spelling (T230) is read as its
    canonical member; one the closed rule does not cover is refused by name."""
    try:
        raw = store.read_json("offers", f"{offer_id}.json")
    except IdentityError as exc:
        raise OfferError(str(exc)) from exc
    raw = _normalise_stored_period(raw, f"offers/{offer_id}.json")
    try:
        return Offer.model_validate(raw)
    except ValidationError as exc:
        raise OfferError(f"offers/{offer_id}.json is not a valid offer: {exc}") from exc


@dataclass(frozen=True)
class SkippedOffer:
    offer_id: str
    reason: str


@dataclass(frozen=True)
class OfferScan:
    offers: tuple[Offer, ...]
    skipped: tuple[SkippedOffer, ...]


UNREADABLE_LOG = "_unreadable.jsonl"


#: Failures that mean "this file is bad", not "the reader is". Anything else
#: raised for every record is a defect in the code (#696 N1).
_DATA_FAULTS = (OfferError, OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError)


def _raise_if_systematic(offers: list[Offer], failures: list[Exception]) -> None:
    """A bug that raises on every record must not read as an empty store.

    Per-record skipping is for malformed files. When nothing loaded and two or
    more records failed with one and the same non-data exception type, that is
    the reader failing, so it is raised instead of reported as zero offers."""
    kinds = {type(exc) for exc in failures}
    if offers or len(failures) < 2 or len(kinds) != 1:
        return
    if not issubclass(next(iter(kinds)), _DATA_FAULTS):
        raise failures[0]


def load_offers(store: ProfileStore, *, record: bool = False) -> OfferScan:
    """Every readable offer in the store; one bad record never aborts the loop.

    A record that cannot be loaded is skipped and reported in `skipped` with
    its reason. `record=True` also writes them to `offers/_unreadable.jsonl`
    (removing a stale one when none remain), so the skip is on disk, not only
    in a return value a caller may drop."""
    offers: list[Offer] = []
    skipped: list[SkippedOffer] = []
    failures: list[Exception] = []
    directory = store.path("offers")
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            if path.name.startswith("_"):
                continue
            if file_safe(path.name) != path.name and (directory / file_safe(path.name)).exists():
                continue  # the old name of an offer also stored under its file-safe one
            try:
                offers.append(load_offer(store, path.stem))
            except (OfferError, OSError, ValueError, RecursionError) as exc:
                # Not only `OfferError`: a non-UTF-8 file (`UnicodeDecodeError`),
                # a directory named `*.json` (`IsADirectoryError`) and deeply
                # nested JSON (`RecursionError`) each escape `load_offer`.
                failures.append(exc)
                skipped.append(
                    SkippedOffer(id_from_name(path.stem), f"{type(exc).__name__}: {exc}")
                )
    _raise_if_systematic(offers, failures)
    if record and directory.is_dir():
        if skipped:
            store.write_text(
                "".join(
                    json.dumps({"offer_id": s.offer_id, "reason": s.reason}, ensure_ascii=False)
                    + "\n"
                    for s in skipped
                ),
                "offers",
                UNREADABLE_LOG,
            )
        else:
            store.path("offers", UNREADABLE_LOG).unlink(missing_ok=True)
    return OfferScan(tuple(offers), tuple(skipped))


# ---------------------------------------------------------------------------
# the gate


def _expect_rejected(label: str, attempt: Callable[[], Any]) -> str | None:
    """Run an adversarial construction; report a violation if it was NOT
    refused. Used by `probe_offers` for every case that must fail."""
    try:
        attempt()
    except (OfferError, ValidationError):
        return None
    return f"{label}: wrongly accepted"


def probe_offers() -> dict[str, Any]:
    """Adversarial checks against the offer schema and the manual connector.

    `offer_schema_violations` is the count of cases that should have been
    refused — an invented field, a malformed id, a blank paste, a guessed
    language — but were accepted anyway. This is the gate's measurement, not
    a summary of the happy path: a run that only exercised valid input would
    report zero violations having tested nothing.
    """
    violations: list[str] = []
    checked = 0

    ad_text = "Backend Engineer wanted. Python, remote.\nSalary DOE."

    # A well-formed paste is accepted, and the text it carries is exactly what
    # was given — no trimming, no collapsing.
    checked += 1
    offer = connect_manual(ad_text)
    if offer.text != ad_text:
        violations.append("verbatim text was altered by a well-formed paste")

    # An invented field must be refused by the schema, not silently dropped or
    # silently accepted — either would defeat `extra="forbid"`'s whole point.
    checked += 1
    with_extra_field = offer.model_dump(mode="json")
    with_extra_field["recruiter_note"] = "fabricated by a connector"
    result = _expect_rejected(
        "invented field 'recruiter_note'", lambda: Offer.model_validate(with_extra_field)
    )
    if result:
        violations.append(result)

    # Blank and whitespace-only pastes must be refused, not stored as empty
    # offers.
    checked += 1
    result = _expect_rejected("blank paste via connect_manual", lambda: connect_manual(""))
    if result:
        violations.append(result)

    checked += 1
    result = _expect_rejected(
        "whitespace-only paste via connect_manual", lambda: connect_manual("   \n\t  ")
    )
    if result:
        violations.append(result)

    # A malformed id (not this module's `sha256:<hex>` shape) must be refused.
    checked += 1
    bad_id = offer.model_dump(mode="json")
    bad_id["id"] = "not-a-hash"
    result = _expect_rejected("malformed id", lambda: Offer.model_validate(bad_id))
    if result:
        violations.append(result)

    # A status outside spec-v2-process §7.1's seven must be refused.
    checked += 1
    bad_status = offer.model_dump(mode="json")
    bad_status["status"] = "ghosted"
    result = _expect_rejected(
        "status outside §7.1's seven", lambda: Offer.model_validate(bad_status)
    )
    if result:
        violations.append(result)

    # `salary.stated` has no default (see `Salary`'s docstring) — omitting it
    # must be refused, not silently defaulted to False.
    checked += 1
    result = _expect_rejected(
        "salary without 'stated'", lambda: Salary.model_validate({"min": 40000})
    )
    if result:
        violations.append(result)

    # Identity: the same paste always yields the same id; a different paste
    # never collides with it.
    checked += 1
    repeated = connect_manual(ad_text)
    if repeated.id != offer.id:
        violations.append("identical paste produced a different offer_id")

    checked += 1
    other = connect_manual("Frontend Engineer wanted. React, hybrid, Barcelona.")
    if other.id == offer.id:
        violations.append("two different pastes collided on the same offer_id")

    # Language is never guessed. A paste with no language given must come back
    # `None`, not a plausible-looking default.
    checked += 1
    if offer.language is not None:
        violations.append("language was invented for a paste that stated none")

    return {
        "offer_schema_violations": len(violations),
        "checks_run": checked,
        "violations": violations,
    }


#: A floor, never the count of the day (T100), on `probe_offers`'s own running
#: `checked` tally rather than a collection this module lists — the scripted
#: scenario run *is* the fixture. Raised to what the probe carries — 10, zero
#: slack — because 8 had drifted two checks under with no margin argued (T159).
MINIMUM_CHECKS = 10


def write_evidence(evidence: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    """Measure `offer_schema_violations` and record it."""
    measured = probe_offers()
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return measured


def _main(argv: list[str]) -> int:
    """`python -m integral.offers [path]` → T11's gate evidence."""
    positional = [arg for arg in argv[1:] if not arg.startswith("--")]
    target = Path(positional[0]) if positional else DEFAULT_EVIDENCE_PATH
    measured = write_evidence(target)
    print(json.dumps(measured, ensure_ascii=False))
    if measured["checks_run"] < MINIMUM_CHECKS:
        print(
            f"only {measured['checks_run']} check(s) were run (floor {MINIMUM_CHECKS}) — "
            "zero violations over nothing is not a measurement",
            file=sys.stderr,
        )
        return 3
    for violation in measured["violations"]:
        print(violation, file=sys.stderr)
    return 1 if measured["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
