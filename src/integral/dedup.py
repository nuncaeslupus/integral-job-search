"""Cross-source dedup by similarity over normalised text, and expiry detection (T13).

**Why precision, not recall.** The two ways this can be wrong are not
symmetric. Missing a duplicate is noise: the candidate sees the same role
twice, mildly annoying, easily ignored. Wrongly merging two distinct roles is
worse and invisible — one of them silently disappears from the candidate's
list and nothing ever tells them it happened. They cannot notice an offer they
never saw. That asymmetry is exactly why the gate is `dedup_precision >= 0.95`
(`TP / (TP + FP)` over seeded pairs, process spec §7.4 / `docs/METHODS.md`
§4.4) rather than a recall floor: a false merge is the failure this task must
almost never commit, and a missed one is the failure it is allowed to make.
The method and its threshold's calibration are registered in
`docs/METHODS.md` §2.8 and §4.6.

**What this is not.** T11's `compute_offer_id` (`integral.offers`) already
content-addresses an offer by its verbatim text — two connections of the exact
same bytes collapse to the same `Offer.id` before either one reaches this
module. Process spec §7.4 gives the same split for tombstones: `text_sha256`
"catches re-collection of *the same listing* and nothing else... cross-posted
near-duplicates are a similarity problem and remain T13's, [and] the honest
summary is that the hash is the cheap half." This module is the other half —
the same ad reworded, retitled by a different portal, or with a source's own
summary or a boilerplate footer stitched on, none of which changes a single
byte-hash but all of which a person recognises as the same posting.

**Normalisation is for comparison only, and never touches the stored offer.**
`Offer.text` stays byte-for-byte verbatim (`offers.py`'s module docstring:
"extraction evidence spans are offsets into it, and a summary would invalidate
every span"). Every function below that needs a comparable form of an ad's
text computes one into a throwaway string or set — `normalise_for_comparison`
takes an `Offer` and returns a `str`; nothing here writes back into `Offer`,
and `Offer` is frozen so nothing here *could*.

**Method: k-word shingling + Jaccard similarity, stdlib only.** Word n-grams
("shingles") over normalised text, compared by Jaccard similarity of the two
shingle sets — the technique behind Broder's near-duplicate web-page detection,
chosen over `difflib.SequenceMatcher` because shingle-set overlap is
insensitive to reordering and to where in the text an edit happened (a
retitled opening line or an appended footer touches only the shingles that
cross that boundary), while `SequenceMatcher`'s longest-common-subsequence
approach is sensitive to exactly that kind of local rearrangement and is
quadratic in text length besides. No new dependency: `re` for tokenising and
plain set arithmetic for the rest.

**The hard case, and how it's handled.** Ads from the same source template
routinely share a long block verbatim — a cookie notice, an equal-opportunity
statement, "similar jobs" navigation — that has nothing to do with the role.
Naive shingle-Jaccard over raw text scores two *unrelated* ads from the same
template as near-duplicates, because the shared boilerplate dominates the
intersection. `_boilerplate_shingles` addresses this by frequency within the
batch being compared: a shingle common enough (more than half the population
it is counted against) is far more likely to be a shared template fragment
than shared *content*. See `SIMILARITY_THRESHOLD` below for how the cutoff was
picked, and `tests/test_dedup.py::test_shared_boilerplate_does_not_merge_distinct_ads`
for the case this exists to fix.

**Why frequency alone is counted over clusters, not raw offers.** A frequency
threshold cannot, by itself, tell shared template text from shared duplicate
content — both recur across the batch by construction. The distinguishing
fact is *what* is recurring: one popular role cross-posted to three portals
recurs across *copies of the same ad*, while a footer recurs across *distinct*
ads. Counting frequency over raw offers conflates the two, because a genuine
crosspost cluster inflates its own content's frequency exactly the way
boilerplate does — and the more of a small batch a popular role's crossposts
happen to fill, the worse this gets: three or more copies of one ad in a batch
of five puts their shared genuine body over the 50% line, `_boilerplate_shingles`
classifies it as template text, and `find_duplicates` erases the very content
it should have matched on. That is the case this module exists to catch, not
an edge case — a popular role is *more* likely to dominate a small batch, not
less. `find_duplicates` therefore runs two passes: pass one scores every pair
on raw, unfiltered shingles at `_RAW_CLUSTER_THRESHOLD` (a stricter cutoff than
`SIMILARITY_THRESHOLD`, calibrated so template overlap alone never crosses it)
to find which offers are copies of the same ad, and collapses each such
cluster to one representative shingle set. Pass two counts frequency over
those representatives — so three copies of one ad contribute one entry to the
corpus, the same as a genuinely unique ad — and re-scores every pair with
*that* boilerplate set. See `_cluster_representatives`,
`tests/test_dedup.py::test_majority_duplicate_cluster_is_not_erased_as_boilerplate`
and the payload for T13's finding-1 review note.

**Expiry is detected here, not acted on.** §7.1 defines seven statuses and the
transitions between them, and §7.3's purge rule and §7.4's tombstones belong to
S5, not this module (see the T13 scope note in `status/plan.md` and
`arsenal/tasks/_history/lo-9e33.md`). `detect_expired` only reports which offers
look expired — past `expires_at`, or dropped from a source's latest listing —
so S5 can carry out the `-> expired` transition. It never writes `Offer.status`
itself.

**Tombstones are consulted here, never written here.** §7.4: an incoming ad
matching a tombstone by `url_canonical` or `text_sha256` must not be re-added
as `new`. `url_canonical` and `text_sha256` are S5's versioned rules (a
canonical-URL choice among several sources carrying the same role; a hash over
S5's own chrome-stripped, volatile-stamp-stripped normalisation, tagged with a
rule version) — computing either one here, in addition, would give the project
two normalisation rules that could quietly disagree about what "the same ad"
means. `tombstone_match` takes those keys as already-computed arguments; it is
the seam this task leaves for S5 to fill in, not a second implementation of
S5's rule.

**Survivor selection prefers the employer's own posting (T75).** Collapsing a
duplicate group is only half the job — `find_duplicates` says which offers
are the same ad, but says nothing about *which one to keep*, and picking one
with no preference for where it came from silently costs a scored dimension
whenever the survivor is an aggregator copy: aggregators routinely strip the
requisition id and the seniority grade that `dimensions/seniority_expectation.yaml`
reads. `select_survivor` and `resolve_canonical_source` add that preference,
ranked by what the caller declares each `source` to be (`SourceKind`), never
by a hard-coded list of aggregator domains — see that section for the full
rule, in particular why liveness always outranks source.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from integral.offers import Offer, SourceKind, Strict, is_advert

# §4.6's site: the two-pass shingled Jaccard score, and §4.4's `dedup_precision`.
METHODS_REF = "METHODS.md#46-near-duplicate-detection--shingled-jaccard-similarity"

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T13.json"


class DedupError(Exception):
    """A tombstone record does not fit the §7.4 contract."""


# ---------------------------------------------------------------------------
# comparison-key normalisation — derived, and never applied to Offer.text


_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def normalise_for_comparison(text: str) -> str:
    """Lowercase, word-tokenise and rejoin — a throwaway comparison key.

    Deliberately simpler than §7.4's tombstone normalisation (which also
    strips a source's chrome, volatile stamps and tracking parameters before
    hashing): that rule exists to make one specific ad hash identically across
    re-scrapes, so it must be exact and versioned. This one only needs to make
    two similar ads compare as similar, so punctuation and casing differences
    ("Python/Django," vs "python django") are the only things worth folding —
    shingling and the boilerplate filter below do the rest of the robustness
    work. Takes and returns a plain `str`; the caller decides what `Offer`
    field it came from, and nothing here can write it back.
    """
    return " ".join(_WORD.findall(text.lower()))


# ---------------------------------------------------------------------------
# shingling + Jaccard


SHINGLE_SIZE = 8
# Broder's original w-shingling paper (near-duplicate web-page detection)
# settled on windows of 8-10 words: short enough that one reworded sentence
# doesn't erase every shingle touching it (a single edit only invalidates
# `SHINGLE_SIZE` shingles around it, not the whole document's set), long
# enough that a shingle is specific to a passage rather than a phrase common
# to any job ad ("apply now" alone is not distinctive; eight consecutive
# words almost always are, outside a shared template block).


def shingles(normalised: str, size: int = SHINGLE_SIZE) -> frozenset[str]:
    """Word `size`-grams of already-normalised text, as a set (order lost).

    Order is deliberately discarded — a retitled ad or a moved paragraph
    changes the *order* of shingles far more than their content, and Jaccard
    over sets is what makes the comparison ignore that. Text shorter than one
    shingle-width collapses to a single shingle of everything there is,
    rather than the empty set: a one-line stub ad should still be able to
    match another copy of the same one-line stub.
    """
    words = normalised.split(" ") if normalised else []
    if not words:
        return frozenset()
    if len(words) < size:
        return frozenset({normalised})
    return frozenset(" ".join(words[i : i + size]) for i in range(len(words) - size + 1))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    """`|intersection| / |union|`. Two empty sets score 0.0, not 1.0 — "both
    ads had no comparable content" is not evidence they are the same ad, and
    a 1.0 there would make an empty-body edge case masquerade as a confident
    duplicate match."""
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


_BOILERPLATE_CORPUS_FRACTION = 0.5
# A shingle carried by more than half of the population it is counted against
# is treated as shared template text rather than shared content. That
# population is cluster *representatives* (see `_cluster_representatives`),
# not raw offers — a shingle genuinely specific to one crosspost cluster's
# content should not be able to out-vote the rest of an arbitrary batch no
# matter how many copies of that one ad the batch happens to contain, while a
# source's cookie notice or EOE statement is stamped onto every ad the source
# template renders and stays a majority once each cluster counts once.
# Calibrated against `tests/test_dedup.py`'s seeded fixture (also
# `write_evidence`'s fixture below): 0.5 is the value at which every seeded
# non-duplicate pair — the same-company/different-role pair and the
# shared-boilerplate/different-job pair specifically — scores under
# `SIMILARITY_THRESHOLD` while every seeded duplicate pair stays over it.


def _boilerplate_shingles(
    shingle_sets: Sequence[frozenset[str]], *, corpus_fraction: float = _BOILERPLATE_CORPUS_FRACTION
) -> frozenset[str]:
    """Shingles common enough across a population to be shared template text.

    Needs at least three items to mean anything: with only two, any shingle
    they happen to share is definitionally in "all of them", which would
    reclassify the exact signal a genuine duplicate pair is found by as
    boilerplate and erase it. Below that population this returns the empty
    set — no filtering — rather than guess. `find_duplicates` calls this over
    cluster representatives, not raw offers, so "population" here means
    distinct listings, not distinct records — see the module docstring's
    "why frequency alone is counted over clusters" section.
    """
    if len(shingle_sets) < 3:
        return frozenset()
    counts: dict[str, int] = {}
    for one_item_shingles in shingle_sets:
        for shingle in one_item_shingles:
            counts[shingle] = counts.get(shingle, 0) + 1
    floor = corpus_fraction * len(shingle_sets)
    return frozenset(shingle for shingle, count in counts.items() if count > floor)


_RAW_CLUSTER_THRESHOLD = 0.30
# Pass-one cutoff (see the module docstring) for "these offers are copies of
# the same ad" on *unfiltered* shingles — deliberately stricter than
# `SIMILARITY_THRESHOLD` because pass one has no boilerplate filter yet to
# protect it: two unrelated ads sharing only a long template footer can score
# surprisingly high on raw Jaccard alone (the seeded fixture's
# Data-Engineer/Frontend-Engineer pair, both carrying the shared footer,
# raw-scores 0.268 with nothing else in common), and clustering them together
# here would feed a false "one listing" into the representative set. 0.30 sits
# above every such footer-only raw score this fixture produces (0.268) and
# below every genuine crosspost's raw score, including the weakest
# (Backend-Developer/Backend-Engineer-Acme at 0.331) — comfortable margin on
# both sides. Like `SIMILARITY_THRESHOLD`, this is a property of the fixture
# and shingle width, not a universal constant.


def _cluster_representatives(
    shingle_sets: Sequence[frozenset[str]], *, cluster_threshold: float = _RAW_CLUSTER_THRESHOLD
) -> list[frozenset[str]]:
    """Group near-identical copies of the same ad and collapse each group to
    one representative shingle set, so a listing collected many times counts
    once toward boilerplate frequency instead of once per copy.

    Union-find over raw (unfiltered) pairwise Jaccard at `cluster_threshold`:
    any two offers scoring above it are the same ad and are merged into one
    group, transitively (a scores with b, b scores with c -> all three group
    together even if a and c's own score is weaker, which is expected for a
    3-way crosspost where the middle copy is a maximally-reworded bridge). A
    group's representative is the *union* of its members' shingle sets, not
    an arbitrarily chosen member — a reworded opening line missing from one
    copy is present in another, and the union keeps the cluster's boilerplate
    footer visible even if only one member happens to carry it (see the
    shared-footer hard negative in `_fixture_batch`, where only one of the
    three Backend-Engineer copies has the footer appended). An offer with no
    near-duplicate in the batch is its own singleton group.
    """
    n = len(shingle_sets)
    parent = list(range(n))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a: int, b: int) -> None:
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    for i, j in combinations(range(n), 2):
        if jaccard(shingle_sets[i], shingle_sets[j]) > cluster_threshold:
            union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    representatives: list[frozenset[str]] = []
    for members in groups.values():
        representative: frozenset[str] = frozenset()
        for member in members:
            representative = representative | shingle_sets[member]
        representatives.append(representative)
    return representatives


SIMILARITY_THRESHOLD = 0.25
# Calibrated against `_fixture_batch` below (shared by the tests and the
# gate, so the number enforced in production is the number the tests check),
# after the two-pass boilerplate filtering described in the module docstring:
# the lowest seeded duplicate pair scores 0.489 (two independent rewordings of
# the same Data Engineer ad) and every seeded non-duplicate pair — including
# both hard negatives, same-company/different-role and
# shared-boilerplate/different-job — scores 0.0. 0.25 sits near the midpoint
# of that gap rather than hugging either edge: comfortable margin below the
# weakest real duplicate, and a wide margin above the strongest confounder
# this fixture could produce. These are the same observed scores the
# single-pass filter produced on this fixture — the majority-cluster failure
# the two-pass rework fixes (see `_majority_cluster_fixture`) does not arise
# in `_fixture_batch` itself (its largest crosspost cluster is 3 of 7 offers,
# 43%, under the 50% boilerplate line even single-pass), so fixing it did not
# move this threshold; it is documented here rather than silently left
# unchanged because that is a property of this fixture, not a proof the two
# algorithms always agree — recalibrate if `_fixture_batch` changes materially
# (a much larger candidate pool, a different `SHINGLE_SIZE`).


def similarity(offer_a: Offer, offer_b: Offer) -> float:
    """Pairwise shingled-Jaccard similarity, no boilerplate filtering.

    Boilerplate filtering (`_boilerplate_shingles`) needs a batch to define
    "common" against; a bare pair has no such population, so two offers
    compared in isolation are compared on their raw shingle sets. Batch dedup
    (`find_duplicates`) is where filtering is applied — this function is the
    building block it and the tests both use for the unfiltered score.
    """
    a = shingles(normalise_for_comparison(offer_a.text))
    b = shingles(normalise_for_comparison(offer_b.text))
    return jaccard(a, b)


@dataclass(frozen=True)
class DuplicateMatch:
    """One pair `find_duplicates` judged to be the same ad. Not persisted —
    computed fresh from whatever batch is passed in, same as `revision.py`'s
    `Stale`."""

    offer_a: str
    offer_b: str
    similarity: float


# Looser than `same_vacancy.TITLE_THRESHOLD` (0.75) on purpose: that rule decides
# "one vacancy" outright, this one only vetoes a text match, and the calibration
# crossposts re-title one role (`Backend Engineer` / `Backend Developer
# (Python/Django)` scores 0.5) while sibling roles (`Backend` / `Frontend
# Engineer`) score 0.33. A starting value between the two; a level word that
# differs scores 0.0 and always vetoes.
_DISTINCT_TITLE_BELOW = 0.4


def _distinct_roles(a: Offer, b: Offer) -> bool:
    """Two adverts of one employer whose stated titles are different roles.

    Sibling roles share a templated body (about-us, benefits, process), so text
    alone can score them above the threshold. The store-time twin rule already
    requires `same_vacancy`; this applies it to the batch path too. Only a stated
    title on both sides can veto: a missing title leaves the text rule in charge.
    """
    # Imported here: same_vacancy -> lifecycle -> dedup would be a cycle at load.
    from integral.same_vacancy import employer_key, title_similarity

    if not (a.title or "").strip() or not (b.title or "").strip():
        return False
    if employer_key(a.company) is None or employer_key(a.company) != employer_key(b.company):
        return False
    return title_similarity(a.title, b.title) < _DISTINCT_TITLE_BELOW


def find_duplicates(
    offers: Sequence[Offer],
    *,
    threshold: float = SIMILARITY_THRESHOLD,
    cluster_threshold: float = _RAW_CLUSTER_THRESHOLD,
) -> list[DuplicateMatch]:
    """Every pair in `offers` that looks like the same ad, batch-aware.

    Byte-identical crossposts never reach here as separate records — T11's
    content-addressed `Offer.id` already collapsed them (skipped below via the
    id-equality check, which only fires if a caller passes the same offer
    twice or two connections that happened to produce identical text). What
    this finds is the near-duplicate: different id, similar enough normalised
    text once shared template shingles are discounted.

    Two-pass, per the module docstring's "why frequency alone is counted over
    clusters" section: pass one (`_cluster_representatives`) groups raw
    near-duplicates so a crosspost cluster counts once toward boilerplate
    frequency no matter how many copies of it the batch contains; pass two
    scores every pair after subtracting the boilerplate found over those
    representatives. A three-or-more-way crosspost cluster that would
    otherwise dominate a small batch (and have its own shared content
    misclassified as template text — the failure this replaces a single-pass
    frequency filter to fix) is what `cluster_threshold` exists to protect.
    """
    prepared = [(offer, shingles(normalise_for_comparison(offer.text))) for offer in offers]
    representatives = _cluster_representatives(
        [one_offer_shingles for _, one_offer_shingles in prepared],
        cluster_threshold=cluster_threshold,
    )
    boilerplate = _boilerplate_shingles(representatives)
    matches: list[DuplicateMatch] = []
    for (offer_a, shingles_a), (offer_b, shingles_b) in combinations(prepared, 2):
        if offer_a.id == offer_b.id:
            continue  # already the same record by T11's content-addressed id
        if _distinct_roles(offer_a, offer_b):
            continue
        score = jaccard(shingles_a - boilerplate, shingles_b - boilerplate)
        if score > threshold:
            matches.append(DuplicateMatch(offer_a.id, offer_b.id, score))
    return matches


# ---------------------------------------------------------------------------
# T75 — survivor selection prefers the employer's own posting, never blindly


# `SourceKind` lives beside `Offer`, which carries it since T172. It is
# declared by whoever assembles the batch — a connector's own metadata, once
# a caller wires that up — never guessed here from a URL, a company name, or
# a hard-coded list of aggregator domains (the task's "what it must not
# become"). A `source` absent from this mapping is treated exactly like a
# declared `"aggregator"`: unranked, neither preferred nor penalised further.
# This module never invents the classification; it only applies whatever
# classification it is given, keyed by `Offer.source` — the connector's own
# name — so a new connector needs an entry wherever this mapping is built,
# never an edit here.

# Mirrors `integral.liveness.Liveness`'s vocabulary rather than importing that
# module: this only needs the *shape* of a verdict ("dead" outranks nothing),
# not `liveness.py`'s network-facing machinery.
Liveness = Literal["live", "dead", "unverified"]


def _is_dead(offer: Offer, liveness: Mapping[str, Liveness]) -> bool:
    return liveness.get(offer.id, "unverified") == "dead"


def _is_employer_source(offer: Offer, source_kind: Mapping[str, SourceKind]) -> bool:
    return source_kind.get(offer.source) == "employer"


def select_survivor(
    group: Sequence[Offer],
    *,
    source_kind: Mapping[str, SourceKind] | None = None,
    liveness: Mapping[str, Liveness] | None = None,
) -> Offer:
    """Which member of one duplicate group to keep.

    **Liveness wins over source rank every time** — the task's own "what it
    must not become": a dead posting on the employer's own site is worth less
    than a live copy anywhere, so liveness is compared *first* and source
    rank only breaks a tie within the same liveness tier. Within a tier, a
    member whose `source` is declared `"employer"` in `source_kind` is
    preferred; `"aggregator"` and an undeclared source are treated
    identically — neither preferred nor penalised further — which is what
    keeps a group with no declared employer resolving exactly as it would
    without this preference at all: `group[0]`, the first member in whatever
    order the caller already provides. This function invents no other
    tie-break.

    Raises `DedupError` on an empty group — there is nothing to survive.
    """
    if not group:
        raise DedupError("select_survivor called with an empty duplicate group")
    source_kind = source_kind or {}
    liveness = liveness or {}

    def rank(offer: Offer) -> tuple[int, int]:
        alive = 0 if _is_dead(offer, liveness) else 1
        employer = 1 if _is_employer_source(offer, source_kind) else 0
        return (alive, employer)

    best = group[0]
    best_rank = rank(best)
    for offer in group[1:]:
        offer_rank = rank(offer)
        if offer_rank > best_rank:
            best, best_rank = offer, offer_rank
    return best


def _group_duplicate_ids(
    offers: Sequence[Offer], matches: Sequence[DuplicateMatch]
) -> list[list[str]]:
    """Connected components over `matches`' pairs, as offer ids, each group
    ordered the way `offers` itself is ordered — so `select_survivor`'s
    "first member wins ties" means `offers`' own order, not an incidental
    dict-iteration order. A singleton (an offer `find_duplicates` matched
    nothing) is dropped: a group of one has no survivor question to answer.
    """
    parent = {offer.id: offer.id for offer in offers}

    def find(offer_id: str) -> str:
        while parent[offer_id] != offer_id:
            parent[offer_id] = parent[parent[offer_id]]
            offer_id = parent[offer_id]
        return offer_id

    def union(a: str, b: str) -> None:
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    for match in matches:
        union(match.offer_a, match.offer_b)

    order = {offer.id: index for index, offer in enumerate(offers)}
    groups: dict[str, list[str]] = {}
    for offer in offers:
        groups.setdefault(find(offer.id), []).append(offer.id)
    return [sorted(ids, key=order.__getitem__) for ids in groups.values() if len(ids) > 1]


@dataclass(frozen=True)
class CanonicalResolution:
    """One duplicate group's survivor, and whether a *live* employer posting
    existed and won.

    `canonical_available` and `canonical_live` are reported separately from
    `resolved_to_canonical` because "no canonical offer in this group" and
    "the canonical offer lost to liveness, correctly" must never be counted
    as the same violation `canonical_source_report` guards against — only the
    third case, a live canonical offer that still lost, is a bug.
    """

    group: tuple[str, ...]
    survivor: str
    canonical_available: bool
    canonical_live: bool
    resolved_to_canonical: bool


def resolve_canonical_source(
    offers: Sequence[Offer],
    *,
    source_kind: Mapping[str, SourceKind] | None = None,
    liveness: Mapping[str, Liveness] | None = None,
    threshold: float = SIMILARITY_THRESHOLD,
    cluster_threshold: float = _RAW_CLUSTER_THRESHOLD,
) -> list[CanonicalResolution]:
    """Group `offers` by `find_duplicates`, then pick a survivor per group
    with `select_survivor`, reporting whether the employer's own posting won
    wherever one was live and in the running."""
    source_kind = source_kind or {}
    liveness = liveness or {}
    matches = find_duplicates(offers, threshold=threshold, cluster_threshold=cluster_threshold)
    by_id = {offer.id: offer for offer in offers}
    resolutions: list[CanonicalResolution] = []
    for ids in _group_duplicate_ids(offers, matches):
        members = [by_id[offer_id] for offer_id in ids]
        survivor = select_survivor(members, source_kind=source_kind, liveness=liveness)
        employer_ids = {offer.id for offer in members if _is_employer_source(offer, source_kind)}
        live_employer_ids = {
            offer_id for offer_id in employer_ids if liveness.get(offer_id, "unverified") != "dead"
        }
        resolutions.append(
            CanonicalResolution(
                group=tuple(ids),
                survivor=survivor.id,
                canonical_available=bool(employer_ids),
                canonical_live=bool(live_employer_ids),
                resolved_to_canonical=survivor.id in employer_ids,
            )
        )
    return resolutions


def canonical_source_report(
    offers: Sequence[Offer],
    *,
    source_kind: Mapping[str, SourceKind] | None = None,
    liveness: Mapping[str, Liveness] | None = None,
) -> dict[str, Any]:
    """T75's evidence payload: how many duplicate groups had a *live*
    canonical (employer) member that still did not survive — that, and only
    that, is the violation this gate counts (see `CanonicalResolution`).

    Written under two keys carrying the same value —
    `duplicate_groups_resolved_away_from_the_canonical_source_evaluated` (the
    task's prose) and `duplicate_groups_evaluated` (the task's dated
    addendum) — because both name the same denominator and the task asks for
    both spellings to keep reading. `gate_status` is `"unmeasured"` whenever
    that denominator is `0`: a duplicate-free input set scores a hollow zero
    violations, which is not evidence the preference works, only that
    nothing tested it.
    """
    resolutions = resolve_canonical_source(offers, source_kind=source_kind, liveness=liveness)
    evaluated = len(resolutions)
    violations = [
        resolution
        for resolution in resolutions
        if resolution.canonical_live and not resolution.resolved_to_canonical
    ]
    return {
        "duplicate_groups_resolved_away_from_the_canonical_source": len(violations),
        "duplicate_groups_resolved_away_from_the_canonical_source_evaluated": evaluated,
        "duplicate_groups_evaluated": evaluated,
        "gate_status": "unmeasured" if evaluated == 0 else "measured",
        "violations": [list(resolution.group) for resolution in violations],
    }


def _canonical_source_fixture() -> tuple[list[Offer], dict[str, SourceKind], dict[str, Liveness]]:
    """Three duplicate groups, each seeded with a known right answer:

    * a Marketing Manager pair — the employer's own posting (`acme_careers`)
      and a live aggregator repost — the employer copy must survive;
    * a Warehouse Supervisor pair — the employer's own posting is *dead*, the
      aggregator repost is live — the aggregator must survive, because
      liveness overrides source rank, never the reverse;
    * a Copywriter pair with no declared employer source at all — the
      survivor must be whichever member `select_survivor` picks with no
      preference in play, i.e. the group's first member in `offers`' order.

    Shared by `probe_canonical_source` (the gate) and importable by tests,
    same reason `_fixture_batch` is: the gate's number and the tests'
    assertions are checked against the same fixture.
    """
    marketing_employer = (
        "We are looking for a Marketing Manager to lead our brand strategy across paid and "
        "organic channels. You will own the content calendar, manage agency relationships, and "
        "report on campaign performance to the leadership team. Experience with marketing "
        "automation tooling, A/B testing and budget forecasting is required. You should be "
        "comfortable presenting results to stakeholders and coordinating with sales on lead "
        "handoff. This is a permanent role based at our headquarters."
    )
    marketing_aggregator = (
        "Great opportunity for a Marketing Manager to lead brand strategy across paid and "
        "organic channels. You will own the content calendar, manage agency relationships, and "
        "report on campaign performance to the leadership team. Experience with marketing "
        "automation tooling, A/B testing and budget forecasting is required. You should be "
        "comfortable presenting results to stakeholders and coordinating with sales on lead "
        "handoff. Competitive salary and flexible working available."
    )
    warehouse_employer = (
        "We need a Warehouse Supervisor to run day-to-day operations across two shifts at our "
        "main distribution centre. You will manage inventory accuracy, coordinate with logistics "
        "on inbound and outbound shipments, and lead a team of pickers and packers. Experience "
        "with warehouse management systems, safety compliance and shift scheduling is required. "
        "You should be comfortable handling escalations and improving throughput for a busy "
        "site. This position reports to the operations manager."
    )
    warehouse_aggregator = (
        "Immediate opening for a Warehouse Supervisor to run day-to-day operations across two "
        "shifts at our main distribution centre. You will manage inventory accuracy, coordinate "
        "with logistics on inbound and outbound shipments, and lead a team of pickers and "
        "packers. Experience with warehouse management systems, safety compliance and shift "
        "scheduling is required. You should be comfortable handling escalations and improving "
        "throughput for a busy site. Night shift differential paid on top of base salary."
    )
    copywriter_a = (
        "We are hiring a Copywriter to write persuasive marketing copy across email, landing "
        "pages and paid social. You will collaborate with designers and the brand team to keep "
        "tone consistent across every channel. Experience with A/B testing headlines and a "
        "portfolio of consumer-facing work is required. You should be comfortable taking "
        "feedback quickly and working to tight campaign deadlines. This role sits within the "
        "growth marketing team."
    )
    copywriter_b = (
        "Exciting opportunity for a Copywriter to write persuasive marketing copy across email, "
        "landing pages and paid social. You will collaborate with designers and the brand team "
        "to keep tone consistent across every channel. Experience with A/B testing headlines and "
        "a portfolio of consumer-facing work is required. You should be comfortable taking "
        "feedback quickly and working to tight campaign deadlines. Remote-friendly with "
        "quarterly in-person offsites."
    )

    offers = [
        Offer(
            id=f"sha256:{201:064x}",
            source="acme_careers",
            title="Marketing Manager",
            company="Acme",
            text=marketing_employer,
        ),
        Offer(
            id=f"sha256:{202:064x}",
            source="jobsboard_agg",
            title="Marketing Manager (Remote)",
            company="Acme Retail",
            text=marketing_aggregator,
        ),
        Offer(
            id=f"sha256:{203:064x}",
            source="acme_careers",
            title="Warehouse Supervisor",
            company="Acme",
            text=warehouse_employer,
        ),
        Offer(
            id=f"sha256:{204:064x}",
            source="jobsboard_agg",
            title="Warehouse Supervisor - Acme",
            company="Acme",
            text=warehouse_aggregator,
        ),
        Offer(
            id=f"sha256:{205:064x}",
            source="jobsboard_agg",
            title="Copywriter",
            company="Nova Media",
            text=copywriter_a,
        ),
        Offer(
            id=f"sha256:{206:064x}",
            source="other_board",
            title="Copywriter (Remote)",
            company="Nova Media",
            text=copywriter_b,
        ),
    ]
    source_kind: dict[str, SourceKind] = {"acme_careers": "employer", "jobsboard_agg": "aggregator"}
    liveness: dict[str, Liveness] = {
        offers[0].id: "live",
        offers[1].id: "live",
        offers[2].id: "dead",
        offers[3].id: "live",
    }
    return offers, source_kind, liveness


def probe_canonical_source() -> dict[str, Any]:
    """T75's gate, measured over `_canonical_source_fixture`."""
    offers, source_kind, liveness = _canonical_source_fixture()
    return canonical_source_report(offers, source_kind=source_kind, liveness=liveness)


DEFAULT_CANONICAL_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T75.json"


def write_canonical_evidence(evidence: Path = DEFAULT_CANONICAL_EVIDENCE_PATH) -> dict[str, Any]:
    """Measure and record T75's evidence, beside T13's own file (see the
    module docstring: "add this record beside it rather than replacing it")."""
    measured = probe_canonical_source()
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return measured


# ---------------------------------------------------------------------------
# expiry detection — reported, never acted on; §7.1's transitions are S5's


@dataclass(frozen=True)
class ExpiryFinding:
    """One offer that looks expired, and why. `detect_expired` returns these;
    it never writes `Offer.status` — the `-> expired` transition and what
    follows from it (§7.3's purge eligibility clock, §7.4's tombstone) are
    S5's, per the T13 scope note in `status/plan.md`."""

    offer_id: str
    reason: Literal["expires_at_passed", "delisted"]
    detail: str


def detect_expired(
    offers: Sequence[Offer],
    *,
    now: datetime,
    still_listed: Mapping[str, frozenset[str]] | None = None,
) -> list[ExpiryFinding]:
    """Which offers look expired, by §7.1's two routes: past `expires_at`, or
    dropped from a source's most recent listing.

    `still_listed` maps a source name to the `source_ref`s that source listed
    on its latest completed collection pass. A source absent from the mapping
    is treated as "no completed pass this round to compare against" and is
    silently skipped for the delisting check — a source that has not been
    re-collected says nothing about whether an ad is still there, and treating
    silence as delisting would expire every offer on the first missed run.
    `still_listed=None` skips the delisting check entirely, for callers with
    only `expires_at` to go on (T12's single connector, for instance).

    **`now` must be timezone-aware.** An ISO `expires_at` ending in `Z` (or
    carrying an explicit offset) parses to an *aware* `datetime.fromisoformat`
    result; comparing that against a naive `now` raises `TypeError` from the
    stdlib rather than a message that points at the cause. Rather than catch
    that and silently assume `now` is UTC — the wrong guess is invisible and
    expires a listing a day early or late for anyone not in UTC, and this
    repo's habit is to refuse rather than guess (see `normalise_for_comparison`
    and `load_tombstones` for the same posture elsewhere in this module) —
    this raises a clear `ValueError` up front, once, rather than a confusing
    `TypeError` from inside the per-offer loop the first time an aware
    `expires_at` is compared. Pass e.g. `datetime.now(UTC)`.

    A per-offer `expires_at` that parses but has **no** timezone (no `Z`, no
    offset) is a different case: it is not malformed, but which zone it means
    is genuinely ambiguous from the string alone, and guessing "the same zone
    as `now`" (the previous behaviour) is exactly the kind of silent
    assumption this function now refuses to make elsewhere. It is treated the
    same as an unparseable value — skipped for this offer, not raised for the
    whole batch, since one record's ambiguous data should not stop every
    other offer in the batch from being checked.
    """
    if now.tzinfo is None:
        raise ValueError(
            "detect_expired requires a timezone-aware `now` — a naive timestamp "
            "cannot be safely compared against an aware `expires_at` (e.g. one "
            "ending in 'Z'), and assuming it means UTC would expire a listing a "
            "day early or late for anyone not in UTC. Pass an aware datetime, "
            "e.g. `datetime.now(UTC)`."
        )
    findings: list[ExpiryFinding] = []
    for offer in offers:
        if not is_advert(offer):  # T255: an open application is not listed anywhere
            continue
        expired_by_date = False
        if offer.expires_at is not None:
            try:
                expires = datetime.fromisoformat(offer.expires_at.replace("Z", "+00:00"))
            except ValueError:
                pass  # malformed expires_at is a schema problem, not this function's to judge
            else:
                if expires.tzinfo is None:
                    pass  # ambiguous zone — refuse to guess; see the docstring above
                elif expires <= now:
                    detail = f"expired at {offer.expires_at}"
                    findings.append(ExpiryFinding(offer.id, "expires_at_passed", detail))
                    expired_by_date = True
        if expired_by_date or still_listed is None:
            continue
        listed = still_listed.get(offer.source)
        if listed is not None and offer.source_ref is not None and offer.source_ref not in listed:
            findings.append(
                ExpiryFinding(
                    offer.id, "delisted", f"{offer.source} no longer lists {offer.source_ref!r}"
                )
            )
    return findings


# ---------------------------------------------------------------------------
# tombstones — consulted here, written by S5


class Posting(Strict):
    """Where one vacancy was seen, and what the board called it there (#1118).

    What tells two adverts with the same text apart. Never the text itself."""

    source: str = ""
    source_ref: str | None = None
    url: str | None = None
    title: str | None = None
    company: str | None = None
    place: str | None = None
    country: str | None = None


class Tombstone(Strict):
    """§7.4's tombstone shape, plus `postings` (#1118). Carries no ad body — that
    is the point of purging, and this module never adds one."""

    offer_id: str
    url: str | None = None
    url_canonical: str | None = None
    text_sha256: str | None = None
    first_seen: str
    purged_at: str
    last_status: str
    resightings: int = Field(ge=0)
    last_resighting: str | None = None
    # #1118. The purged offer's own posting, then the ones merged into it. Empty on
    # a row written before the field existed, which is read by its `url` alone.
    postings: tuple[Posting, ...] = ()


def load_tombstones(path: Path) -> list[Tombstone]:
    """Read `offers/tombstones.jsonl`, one tombstone per line. Raises
    `DedupError` on anything that does not fit §7.4's shape — a loader raises
    when what it's given cannot become the thing it promises, same rule as
    `offers.load_offer`."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DedupError(f"cannot read tombstones at {path}: {exc}") from exc
    tombstones: list[Tombstone] = []
    for line_number, line in enumerate(raw.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
            tombstones.append(Tombstone.model_validate(payload))
        except Exception as exc:
            raise DedupError(f"{path}:{line_number} is not a valid tombstone: {exc}") from exc
    return tombstones


def tombstone_match(
    tombstones: Sequence[Tombstone],
    *,
    url_canonical: str | None = None,
    text_sha256: str | None = None,
) -> Tombstone | None:
    """Whether an incoming ad matches a purge tombstone, so collection does
    not re-add it as `new` (§7.4).

    `url_canonical` and `text_sha256` are supplied by the caller — S5's rules,
    not recomputed here; see the module docstring. Passing neither always
    returns `None` rather than matching everything: an unmatchable candidate
    is not evidence of a match. This only *finds* the tombstone; incrementing
    `resightings`, dropping the candidate, and handling an explicit revival
    (§7.4: "if the candidate pastes or asks for a tombstoned ad, it is
    restored as `new`... the tombstone survives") are S5's to do with the
    result.
    """
    if url_canonical is None and text_sha256 is None:
        return None
    for tombstone in tombstones:
        if url_canonical is not None and tombstone.url_canonical == url_canonical:
            return tombstone
        if text_sha256 is not None and tombstone.text_sha256 == text_sha256:
            return tombstone
    return None


# ---------------------------------------------------------------------------
# the gate


# "A precision of 1.0 over two pairs is not a measurement" (payload). Raised to
# what the seeded batch below carries — 21, zero slack — because 15 tolerated
# six deleted pairs silently, with no margin argued for the gap (T159). The
# margin this used to argue lived in a comment *below* the assignment
# (`_comment_block_above` only reads the block above a declaration, so it was
# invisible to the sweep regardless of what it said) — 7 offers -> C(7,2) = 21
# judged pairs is still exactly what the fixture batch below produces.
MINIMUM_PAIRS = 21


def _fixture_batch() -> tuple[list[Offer], frozenset[frozenset[str]]]:
    """A small labelled batch: which offer-id pairs are true duplicates.

    Shared by `probe_dedup` (the gate) and importable by tests, so the gate's
    number and the tests' assertions are checked against the same fixture
    rather than two fixtures drifting apart. Composition, by design:

    * a 3-way crosspost cluster (`t13-1a/1b/1c`) — reworded title, reworded
      body, and a shared-boilerplate footer appended, all naming the same
      Backend Engineer role at Acme — 3 true-duplicate pairs;
    * a 2-way crosspost cluster (`t13-2a/2b`) for a different role at a
      different company, also carrying the *same* boilerplate footer as
      `t13-1c` — 1 true-duplicate pair, and the hard negative: `1c` and `2a`/
      `2b` share a long block verbatim yet must not merge;
    * `t13-3`, a distinct role at the *same company* as the first cluster —
      the other hard negative (`test_distinct_roles_at_same_company_are_not_merged`);
    * `t13-4`, an unrelated ad with nothing in common with the rest.

    Every other pair among these seven is an implicit true negative.
    """
    boilerplate = (
        "Equal opportunity employer. We celebrate diversity and are committed "
        "to creating an inclusive environment for all employees. By applying "
        "you consent to our processing of your data for recruitment purposes "
        "in accordance with our privacy policy. This posting may use cookies "
        "and similar tracking technology to measure engagement with similar "
        "job recommendations shown after this listing."
    )
    backend_body = (
        "We are looking for a Backend Engineer to join our platform team. "
        "You will design and build services in Python and Django, own our "
        "core billing pipeline, and work closely with product to ship "
        "reliable APIs. We use PostgreSQL, Celery and run everything on "
        "Kubernetes. You should be comfortable with REST API design, "
        "database schema migrations and on-call rotations. Experience with "
        "event-driven architecture is a plus. Remote friendly, flexible "
        "hours, and a strong emphasis on code review and testing."
    )
    backend_body_reworded = (
        "Great opportunity for a Backend Engineer to join a growing team. "
        "You will design and build services in Python and Django, own our "
        "core billing pipeline, and work closely with product to ship "
        "reliable APIs. We use PostgreSQL, Celery and run everything on "
        "Kubernetes. You should be comfortable with REST API design, "
        "database schema migrations and on-call rotations. Experience with "
        "event-driven architecture is a plus. Competitive salary and a "
        "generous learning budget for the right candidate."
    )
    data_body = (
        "We are hiring a Data Engineer to build and maintain our analytics "
        "pipelines. You will work with Spark and Airflow to move data from "
        "our production systems into the warehouse, design dimensional "
        "models, and partner with analysts on data quality. Experience with "
        "streaming ingestion, dbt and cloud data warehouses is preferred. "
        "You should be comfortable writing complex SQL, tuning query "
        "performance and documenting data lineage for a growing team."
    )
    data_body_reworded = (
        "Exciting opening for a Data Engineer on our growing team. "
        "You will work with Spark and Airflow to move data from "
        "our production systems into the warehouse, design dimensional "
        "models, and partner with analysts on data quality. Experience with "
        "streaming ingestion, dbt and cloud data warehouses is preferred. "
        "You should be comfortable writing complex SQL, tuning query "
        "performance and documenting data lineage. Hybrid working available "
        "for local candidates."
    )
    frontend_body = (
        "We need a Frontend Engineer to own our customer-facing React "
        "application. You will build accessible, responsive UI components, "
        "work with designers on interaction details, and profile and "
        "improve rendering performance. TypeScript, CSS architecture and "
        "browser testing experience required. You'll collaborate with "
        "backend engineers on API contracts but the day-to-day is entirely "
        "front-of-stack: component libraries, visual regression testing and "
        "accessibility audits."
    )
    sales_body = (
        "We are seeking a Sales Manager to lead our regional sales team. "
        "You will set quarterly targets, coach account executives, and "
        "build relationships with enterprise customers across the region. "
        "Experience with CRM tooling, forecasting and running a pipeline "
        "review is required. Frequent regional travel expected. This is a "
        "leadership role reporting directly to the VP of Sales, with "
        "quota-carrying responsibility for the whole territory."
    )

    offers = [
        Offer(
            id=f"sha256:{1:064x}",
            source="portal-a",
            title="Backend Engineer",
            company="Acme",
            text=backend_body,
        ),
        Offer(
            id=f"sha256:{2:064x}",
            source="portal-b",
            title="Backend Developer (Python/Django)",
            company="Acme SL",
            text=backend_body_reworded,
        ),
        Offer(
            id=f"sha256:{3:064x}",
            source="portal-c",
            title="Backend Engineer - Acme",
            company="Acme",
            text=backend_body + " " + boilerplate,
        ),
        Offer(
            id=f"sha256:{4:064x}",
            source="portal-a",
            title="Data Engineer",
            company="Nimbus",
            text=data_body + " " + boilerplate,
        ),
        Offer(
            id=f"sha256:{5:064x}",
            source="portal-d",
            title="Data Engineer (Analytics)",
            company="Nimbus Analytics",
            text=data_body_reworded + " " + boilerplate,
        ),
        Offer(
            id=f"sha256:{6:064x}",
            source="portal-a",
            title="Frontend Engineer",
            company="Acme",
            text=frontend_body + " " + boilerplate,
        ),
        Offer(
            id=f"sha256:{7:064x}",
            source="portal-e",
            title="Sales Manager",
            company="Regional Retail Group",
            text=sales_body,
        ),
    ]
    duplicate_pairs = frozenset(
        frozenset(pair)
        for pair in (
            (offers[0].id, offers[1].id),
            (offers[0].id, offers[2].id),
            (offers[1].id, offers[2].id),
            (offers[3].id, offers[4].id),
        )
    )
    return offers, duplicate_pairs


MINIMUM_CLUSTER_PAIRS = 3
# The review note behind the majority-duplicate-cluster fix (finding 1) is
# explicit: the regression fixture needs "at least three near-identical
# copies" — two copies cannot demonstrate the failure at all (a pair is never
# a majority of anything smaller than itself), so this floor is 3, matching
# `C(3, 2)` = 3 judged pairs at minimum. Same purpose as `MINIMUM_PAIRS`: a
# clean recall number over a fixture too small to exercise the bug is not a
# measurement.


def _majority_cluster_fixture() -> tuple[list[Offer], frozenset[frozenset[str]]]:
    """A batch where one role's crossposts are a majority of the population —
    the case finding 1's review note describes and `_fixture_batch` does not
    exercise (its own largest cluster tops out at 3 of 7 offers, 43%, under
    the 50% boilerplate line even before the two-pass fix).

    Three independently reworded DevOps Engineer postings (`t13-maj-1/2/3`,
    genuinely the same role, sharing a long unreworded core paragraph) plus
    two unrelated single ads (Marketing Manager, Warehouse Supervisor) — 5
    offers total, so the DevOps cluster is 3/5 = 60% of the batch, over the
    boilerplate line. None of the five carry a shared template footer: this
    fixture isolates the majority-cluster failure from the boilerplate case
    `_fixture_batch` already covers, so a regression here cannot be masked by
    (or mistaken for) that other mechanism. Under the single-pass filter this
    reworked from, every one of the three true-duplicate pairs below scored
    exactly 0.0 — the shared genuine content was reclassified as boilerplate
    and erased. See
    `tests/test_dedup.py::test_majority_duplicate_cluster_is_not_erased_as_boilerplate`.
    """
    devops_body = (
        "We are hiring a DevOps Engineer to own our deployment and "
        "infrastructure automation. You will build and maintain CI/CD "
        "pipelines, manage our Kubernetes clusters, and drive observability "
        "across services with Prometheus and Grafana. Experience with "
        "Terraform, AWS and container orchestration is required. You should "
        "be comfortable writing Bash and Python tooling, running incident "
        "response, and improving deployment safety through canary releases "
        "and automated rollbacks for a growing platform team."
    )
    devops_reworded_1 = (
        "Great opportunity for a DevOps Engineer to join our platform group. "
        "You will build and maintain CI/CD pipelines, manage our Kubernetes "
        "clusters, and drive observability across services with Prometheus "
        "and Grafana. Experience with Terraform, AWS and container "
        "orchestration is required. You should be comfortable writing Bash "
        "and Python tooling, running incident response, and improving "
        "deployment safety through canary releases. Remote-friendly with a "
        "flexible schedule."
    )
    devops_reworded_2 = (
        "Exciting DevOps Engineer opening on a fast-moving infrastructure "
        "team. You will build and maintain CI/CD pipelines, manage our "
        "Kubernetes clusters, and drive observability across services with "
        "Prometheus and Grafana. Experience with Terraform, AWS and "
        "container orchestration is required. You should be comfortable "
        "writing Bash and Python tooling, running incident response, and "
        "improving deployment safety through canary releases. Competitive "
        "equity and unlimited PTO."
    )
    marketing_body = (
        "We are looking for a Marketing Manager to lead campaign strategy "
        "across paid and organic channels. You will own our content "
        "calendar, manage agency relationships, and report on campaign "
        "performance to leadership. Experience with marketing automation "
        "tooling, A/B testing and budget forecasting is required. You should "
        "be comfortable presenting results to stakeholders and coordinating "
        "with sales on lead handoff for a growing demand generation "
        "function."
    )
    warehouse_body = (
        "We need a Warehouse Supervisor to run day-to-day operations across "
        "two shifts. You will manage inventory accuracy, coordinate with "
        "logistics on inbound and outbound shipments, and lead a team of "
        "pickers and packers. Experience with warehouse management systems, "
        "safety compliance and shift scheduling is required. You should be "
        "comfortable handling escalations and improving throughput for a "
        "busy distribution centre."
    )

    offers = [
        Offer(
            id=f"sha256:{101:064x}",
            source="portal-a",
            title="DevOps Engineer",
            company="Nimbus",
            text=devops_body,
        ),
        Offer(
            id=f"sha256:{102:064x}",
            source="portal-b",
            title="DevOps Engineer (Infra)",
            company="Nimbus Cloud",
            text=devops_reworded_1,
        ),
        Offer(
            id=f"sha256:{103:064x}",
            source="portal-c",
            title="Infrastructure / DevOps Engineer",
            company="Nimbus",
            text=devops_reworded_2,
        ),
        Offer(
            id=f"sha256:{104:064x}",
            source="portal-d",
            title="Marketing Manager",
            company="Acme Retail",
            text=marketing_body,
        ),
        Offer(
            id=f"sha256:{105:064x}",
            source="portal-e",
            title="Warehouse Supervisor",
            company="Acme Retail",
            text=warehouse_body,
        ),
    ]
    duplicate_pairs = frozenset(
        frozenset(pair)
        for pair in (
            (offers[0].id, offers[1].id),
            (offers[0].id, offers[2].id),
            (offers[1].id, offers[2].id),
        )
    )
    return offers, duplicate_pairs


def probe_dedup() -> dict[str, Any]:
    """Measure `dedup_precision` over the seeded fixture, and report what
    went wrong if anything did. `failures` records false positives — a false
    negative (a missed duplicate) hurts recall, which the declared gate does
    not measure, and a miss in `_fixture_batch` alone is not treated as a
    module failure; it is still visible in `predicted_positive` vs.
    `duplicate_pairs_seeded` for a human to notice.

    Alongside `dedup_precision`, this also runs `_majority_cluster_fixture`
    and reports its recall (`majority_cluster_recall`,
    `majority_cluster_missed`) — the recall-side probe finding 1's review
    note asked for. `dedup_precision` stays the payload's declared gate
    (unchanged); the majority-cluster numbers are recorded alongside it in
    the same evidence file so the fix that finding 1 required has a
    measurement that would catch it coming back, without redefining what the
    declared gate means.
    """
    offers, duplicate_pairs = _fixture_batch()
    total_pairs = len(offers) * (len(offers) - 1) // 2
    matches = find_duplicates(offers)
    predicted = {frozenset((match.offer_a, match.offer_b)) for match in matches}

    true_positives = predicted & duplicate_pairs
    false_positives = predicted - duplicate_pairs
    missed = duplicate_pairs - predicted

    failures = [
        f"false positive: {sorted(pair)} flagged as a duplicate but is not one"
        for pair in sorted(false_positives, key=sorted)
    ]

    precision = len(true_positives) / len(predicted) if predicted else 0.0

    majority_offers, majority_pairs = _majority_cluster_fixture()
    majority_matches = find_duplicates(majority_offers)
    majority_predicted = {frozenset((match.offer_a, match.offer_b)) for match in majority_matches}
    majority_missed = majority_pairs - majority_predicted
    majority_recall = (
        len(majority_pairs & majority_predicted) / len(majority_pairs) if majority_pairs else 0.0
    )

    return {
        "dedup_precision": precision,
        "pairs_judged": total_pairs,
        "duplicate_pairs_seeded": len(duplicate_pairs),
        "predicted_positive": len(predicted),
        "true_positives": len(true_positives),
        "false_positives": len(false_positives),
        "missed_duplicates": len(missed),
        "failures": failures,
        "majority_cluster_pairs_seeded": len(majority_pairs),
        "majority_cluster_recall": majority_recall,
        "majority_cluster_missed": len(majority_missed),
    }


def write_evidence(evidence: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    """Measure `dedup_precision` (the declared gate) and the majority-cluster
    recall probe over their fixtures, and record both."""
    measured = probe_dedup()
    if measured["failures"]:
        # A false positive elsewhere must not be reported behind a clean
        # precision number computed some other way.
        measured["dedup_precision"] = (
            0.0 if not measured["predicted_positive"] else measured["dedup_precision"]
        )
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return measured


def _dedup_report(measured: dict[str, Any]) -> int:
    """T13's CLI report and exit code, factored out of `_main` so both this
    module's gates run unconditionally — see `_main`'s docstring."""
    if measured["pairs_judged"] < MINIMUM_PAIRS:
        print(
            f"only {measured['pairs_judged']} pair(s) were judged (floor {MINIMUM_PAIRS}) — "
            "a precision of 1.0 over two pairs is not a measurement",
            file=sys.stderr,
        )
        return 3
    if measured["majority_cluster_pairs_seeded"] < MINIMUM_CLUSTER_PAIRS:
        print(
            f"only {measured['majority_cluster_pairs_seeded']} majority-cluster pair(s) were "
            f"judged (floor {MINIMUM_CLUSTER_PAIRS}) — the recall probe needs at least three "
            "near-identical copies to exercise the bug it guards against",
            file=sys.stderr,
        )
        return 3
    for failure in measured["failures"]:
        print(failure, file=sys.stderr)
    if measured["majority_cluster_missed"]:
        print(
            f"majority-cluster recall regression: {measured['majority_cluster_missed']} of "
            f"{measured['majority_cluster_pairs_seeded']} seeded crosspost pair(s) were not "
            "found — a duplicate cluster large enough to dominate its batch is being erased "
            "as boilerplate again",
            file=sys.stderr,
        )
    return 1 if measured["failures"] or measured["majority_cluster_missed"] else 0


def _canonical_source_cli_report(measured: dict[str, Any]) -> int:
    """T75's CLI report and exit code — the `gate_status` third outcome (see
    `canonical_source_report`'s docstring) is 0, not a failure: it means
    nothing was evaluated, which `gate_evidence.py` reads via `status-key`
    and turns into its own exit 3, not this one's job to duplicate."""
    if measured["gate_status"] == "unmeasured":
        print(
            "duplicate_groups_resolved_away_from_the_canonical_source: UNMEASURED — "
            f"{measured['duplicate_groups_evaluated']} duplicate group(s) evaluated. "
            "Not a pass and not a fail.",
            file=sys.stderr,
        )
        return 0
    for group in measured["violations"]:
        print(
            f"canonical-source violation: group {group} resolved away from its live "
            "employer posting",
            file=sys.stderr,
        )
    return 1 if measured["duplicate_groups_resolved_away_from_the_canonical_source"] else 0


def _main(argv: list[str]) -> int:
    """`python -m integral.dedup [path]` -> T13's and T75's gate evidence —
    one module, two gates, the same pattern `integral.ats._main` uses: both
    are written from this one entry point rather than needing a second
    `_main` `make evidence` would have to discover separately."""
    positional = [arg for arg in argv[1:] if not arg.startswith("--")]
    target = Path(positional[0]) if positional else DEFAULT_EVIDENCE_PATH
    measured = write_evidence(target)
    print(json.dumps(measured, ensure_ascii=False))
    dedup_exit = _dedup_report(measured)

    canonical_measured = write_canonical_evidence()
    print(json.dumps(canonical_measured, ensure_ascii=False))
    canonical_exit = _canonical_source_cli_report(canonical_measured)

    if 3 in (dedup_exit, canonical_exit):
        return 3
    return 1 if (dedup_exit or canonical_exit) else 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
