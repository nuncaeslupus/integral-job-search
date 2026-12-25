"""T90 — a constraint the candidate stated is applied to the next search.

Twice the candidate said fintech and e-commerce were not of interest. Twice
more, frontend and cloud. All four kept arriving, and the candidate's own
diagnosis was the right question:

    Did you search for the ads all together at the beginning or are you
    adding filters with everything I'm telling you?

That question separates the two designs, and from the outside they are
indistinguishable **until the candidate rules something out and sees it
again**. A search executed once and re-sorted looks exactly like a search that
learns, right up to the moment it fails. The candidate reached that moment at
step 5 and lost confidence in the tool.

**A rank penalty is not an exclusion.** `weights.py` can push a fintech advert
to position 97 and it still appears, which is the observed behaviour and reads
as not listening. So the exclusion has to reach the *query*, before offers are
fetched — `next_query` is that path, and `Presentation.penalty_applied` exists
so the gate can say out loud that a demotion does not satisfy it.

**Note the asymmetry with the hard constraints**, which are
constraints — permit, location, salary floor. A sector distaste is soft: it
must not silently delete a role that is otherwise a strong match. So the metric
is not "never fetched". It is that a restated exclusion is either honoured or
**named**, with the reason it survived, in words the candidate reads. An
override with no reason is not an override; it is the silent resurfacing with
an extra field attached, and `Override` refuses to be constructed that way.

What this does not buy: nothing here decides *when* a strong match is strong
enough to override. That is a judgement the ranking makes and this module only
requires it to be spoken.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import sys
import unicodedata
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from integral import publisher_kind, skill_requirement, topic_scope
from integral.candidate import CONSTRAINT_FIELD_NAMES, FIELD_MODELS
from integral.identity import IdentityError, ProfileStore
from integral.offers import Offer, names_an_employer
from integral.profile import EvidenceLog, EvidenceRow, ProfileError

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T90.json"

#: Where what the candidate ruled out lives, beside the aim and for the same
#: reason (`search_terms.AIM_FILE`): a stated topic is not a hard constraint
#: (D-20's gate says every pinned field is one), it shapes what the search
#: **returns**. `sourcing.source` reads it itself, so no caller has to remember
#: to hand it over — T203 is what happens when a correct module waits for one to.
EXCLUSIONS_FILE = ("search", "exclusions.json")
#: T221: listed rows the candidate's words show rule out no kind of work.
ACKNOWLEDGEMENTS_FILE = ("search", "exclusion_acknowledgements.json")

#: T221: dimensions whose rows are about *which work* — a topic the candidate
#: rules out — never about how the work is done. The owner's decision
#: (2026-10-01); a row tagged with one is recorded, never acknowledged.
TOPIC_DIMENSIONS: frozenset[str] = frozenset(
    {
        "ai_in_the_work",
        "company_stage",
        "domain_knowledge",
        "mission_alignment",
        "product_vs_services",
    }
)

#: A zero over nothing shown is not a pass. Four exclusions were restated in
#: the live session and each arrived again; the probe puts at least that many
#: presentations through the check before its count means anything.
MINIMUM_PRESENTATIONS = 8


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Exclusion(Strict):
    """Something the candidate ruled out, in their own words.

    `about` is `<facet>:<value>` — the same shape `ScopeDecision.about` uses,
    so a facet means the same thing on both sides of the conversation.
    `words` is what they actually said: it is what gets quoted back when an
    override has to be justified, and a paraphrase there is how a candidate
    ends up arguing with a summary of themselves.
    """

    about: str
    stated_at_cycle: int = Field(ge=1)
    words: str
    #: Other surface forms of the same topic, in Spanish, English and Catalan,
    #: which the session recording it supplies ("banca", "banking", "bancari").
    #: Serving code may not read the corpus's concept map (`corpus_scope`), so
    #: the cross-language half of the topic is carried on the row instead.
    #: Optional, so rows written before this field existed still load.
    terms: tuple[str, ...] = ()

    @property
    def facet(self) -> str:
        return self.about.partition(":")[0]

    @property
    def value(self) -> str:
        return self.about.partition(":")[2]

    @model_validator(mode="after")
    def _it_names_a_facet_and_a_value(self) -> Exclusion:
        facet, sep, value = self.about.partition(":")
        if not (facet.strip() and sep and value.strip()):
            raise ValueError(f"about {self.about!r} is not the <facet>:<value> a scope row records")
        if not self.words.strip():
            raise ValueError("an exclusion with no words is one the candidate cannot be shown")
        return self


class Override(Strict):
    """Why one advert survived an exclusion the candidate stated.

    The reason is mandatory and is not a status code. It is read aloud to the
    candidate, which is the entire difference between an escape hatch and a
    leak: an exclusion overridden silently is indistinguishable from one that
    was never applied, and the candidate has already told us what that feels
    like.
    """

    about: str
    reason: str

    @model_validator(mode="after")
    def _the_reason_is_something_a_candidate_can_read(self) -> Override:
        if not self.reason.strip():
            raise ValueError(
                "an override with no reason is not an override — it is the silent "
                "resurfacing this task exists to stop, with an extra field attached"
            )
        return self


class Candidate(Strict):
    """The little of an advert this module reads.

    Not `offers.Offer`: that model forbids extra fields and carries a dozen
    this check never looks at, and requiring a full offer to ask "was this
    ruled out" would make the question expensive enough to skip.
    """

    offer_id: str
    title: str | None = None
    text: str
    #: The employer's name is part of what an advert says: "Banco Sabadell"
    #: whose text never repeats the word is still a bank.
    employer: str | None = None
    #: T229. The skills the advert's step-8 extraction lists as *required*.
    #: `None` is **pending** — no extraction (or none with a skills reading)
    #: yet — and is shown, never held; `()` is "read, and requires none".
    required_skills: tuple[str, ...] | None = None


def candidate_of(offer: Offer, store: ProfileStore | None = None) -> Candidate:
    """The one place a stored `Offer` becomes what `matches` reads.

    Every path by which an offer reaches the candidate — a sourced row, a
    stored offer about to be presented, a reaction stimulus — goes through
    this and `ruled_out_by`, so a field added to the check is added once.

    With a `store`, the advert's step-8 extraction is read for the skills it
    requires (T229); without one every `skill:` exclusion is pending on it.
    """
    return Candidate(
        offer_id=offer.id,
        title=offer.title,
        text=offer.text,
        employer=offer.company,
        required_skills=(
            skill_requirement.required_skills_in(store, offer.id, offer.text, offer.title)
            if store is not None
            else None
        ),
    )


class Presentation(Strict):
    """One advert as the candidate sees it — position, demotion and all."""

    candidate: Candidate
    rank: int = Field(ge=1)
    #: True when the ranking pushed this down for matching an exclusion. It
    #: does **not** exempt anything; the field exists so the evidence can show
    #: that a demotion was counted, because "we already penalise it" was the
    #: answer that let this ship.
    penalty_applied: bool = False
    override: Override | None = None

    def say(self) -> str:
        """What the candidate is told about this advert surviving an exclusion."""
        if self.override is None:
            return ""
        return (
            f"{self.candidate.title or self.candidate.offer_id}: dijiste que "
            f"{self.override.about.partition(':')[2]} no, y aun así te lo enseño — "
            f"{self.override.reason}. Si prefieres que no vuelva a aparecer, dímelo."
        )


class Resurfaced(Strict):
    """One advert the candidate ruled out and saw anyway."""

    about: str
    offer_id: str
    rank: int
    penalty_applied: bool


class SearchQuery(Strict):
    """The request handed to the connectors for one cycle.

    `excluded` is carried on the query rather than applied afterwards because
    that is the whole finding: a filter that runs after the fetch is a ranking,
    and the candidate can tell the difference.
    """

    cycle: int = Field(ge=1)
    terms: tuple[str, ...]
    excluded: tuple[str, ...] = ()


def next_query(previous: SearchQuery, stated: Iterable[Exclusion]) -> SearchQuery:
    """The next cycle's request, carrying everything ruled out so far.

    Accumulating rather than replacing: an exclusion the candidate has to
    restate every cycle is the reported bug wearing the fix's clothes. It
    leaves only when someone lifts it, which is a different act with its own
    record.
    """
    return SearchQuery(
        cycle=previous.cycle + 1,
        terms=previous.terms,
        excluded=tuple(sorted(set(previous.excluded) | {e.about for e in stated})),
    )


def excluded_terms(query: SearchQuery) -> tuple[str, ...]:
    """The values a connector is asked to leave out, facets stripped.

    A connector takes words, not `<facet>:<value>` pairs. Keeping the pair on
    the query and stripping it here means the record stays reviewable while
    the request stays something a board can actually answer.
    """
    return tuple(about.partition(":")[2] for about in query.excluded)


#: Every spelling of the join between two words: the ASCII hyphen, the six
#: Unicode dashes, the underscore and the slash.
_SEPARATORS = r"[\u2010-\u2015\-_/]"


def _fold(text: str, join: str) -> str:
    """Lowercased, accent-stripped, with every separator rewritten as `join`.

    The candidate said "e-commerce"; adverts say "ecommerce", "E-Commerce" and
    "e-commerce" with a non-breaking hyphen (U+2011). A matcher that only catches the
    candidate's spelling is a filter that reads as not listening in exactly
    the way this task is about.

    `join` is the half review found missing on #285. **Deleting** separators is
    what makes "ecommerce" match "e-commerce" — and it also turns
    "fintech-focused scale-up" into "fintechfocused", where the word-boundary
    lookahead then rejects the needle "fintech" and the gate records a pass
    over an advert the candidate ruled out. Fail-open, in the one direction
    this module exists to close. So both foldings are computed and a hit in
    either is a match: deletion catches the compound spelled as one word,
    a space catches the compound spelled as two.
    """
    decomposed = unicodedata.normalize("NFKD", text.lower().replace("\u2019", "'"))
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(_SEPARATORS, join, stripped)


#: The endings a stated word may take and still be the same topic — the closed
#: rule that replaces listing every wording. Each language declares its own
#: plural, gender and adjective endings, and **all three are applied to every
#: word**, because an advert's language is not the candidate's and the same
#: topic arrives in any of them (ES/EN/CA are treated identically). Applied to
#: the folded (accent-free, lowercase) stem, so "bancària" is `banc` + `aria`.
#: A continuation outside this set is **not** the topic: `cloud` + `flare`.
SUFFIXES: dict[str, tuple[str, ...]] = {
    "es": ("s", "es", "a", "as", "o", "os", "e", "ario", "aria", "arios", "arias"),
    "en": ("s", "es", "ed", "er", "ers", "ing", "ary", "ist", "ists"),
    "ca": ("s", "es", "a", "as", "o", "os", "ari", "aris", "aria", "aries"),
}
#: Where the stem of an abstract noun stops, so the adjective built on it is
#: reached too: `publicidad` -> `publici` + `tario` (`publicitario`).
_ABSTRACT_ENDINGS = ("dad", "tat", "ty")
_ABSTRACT_SUFFIXES = ("tario", "taria", "tarios", "tarias", "tari", "taris", "tary")
_MIN_STEM = 4
#: Where a stem's own last letters change between its forms, so an ending
#: alone cannot reach the other: `cryptocurrency`/`cryptocurrencies` (EN y/i),
#: `construcció`/`construccions` (CA and ES o/on, folded), and the closed
#: spelling rule for a consonant before e/i — CA c/qu (`banca`/`banques`),
#: g/gu (`botiga`/`botigues`), j/g (`granja`/`granges`), ES z/c
#: (`cruz`/`cruces`); ç and gü need no pair, `_fold` already strips them.
#: Each pair is applied in **both** directions to every stem, so the
#: candidate's singular finds the advert's plural and the reverse.
STEM_ALTERNATIONS: tuple[tuple[str, str], ...] = (
    ("y", "i"),
    ("o", "on"),
    ("c", "qu"),
    ("g", "gu"),
    ("j", "g"),
    ("z", "c"),
)


def _stems(needle: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The stems a folded word is matched by, and the endings each may take.

    The word itself; the word without its plural `s`/`es` (the candidate says
    "fintechs", the advert "FinTech"); that without its final vowel (`banca`
    -> `banc`, so `banco`, `bancario`); and, for an abstract noun, the stem of
    its adjective. A stem shorter than `_MIN_STEM` is never cut further, so a
    three-letter value stays itself.
    """
    base = needle
    for plural in ("es", "s"):
        if base.endswith(plural) and len(base) - len(plural) >= _MIN_STEM:
            base = base[: -len(plural)]
            break
    stems = {needle, base}
    if base[-1:] in "aeo" and len(base) - 1 >= _MIN_STEM:
        stems.add(base[:-1])
    for a, b in STEM_ALTERNATIONS:
        for this, other in ((a, b), (b, a)):
            for stem in tuple(stems):
                root = stem[: -len(this)]
                if stem.endswith(this) and len(root + other) >= _MIN_STEM:
                    stems.add(root + other)
    endings = {"", *(e for group in SUFFIXES.values() for e in group)}
    abstract = [
        base[: -len(a)] for a in _ABSTRACT_ENDINGS if base.endswith(a) and len(base) > len(a) + 3
    ]
    forms = tuple(sorted(stems, key=len, reverse=True))
    suffixes = tuple(sorted(endings, key=len, reverse=True))
    return (forms + tuple(abstract), suffixes + (_ABSTRACT_SUFFIXES if abstract else ()))


# --- Legal forms: a grammar, not a list of examples ---------------------------
#
# A company name ends in a legal form, and a form left in the key is FAIL-OPEN
# (the excluded employer reads as a different one and passes). So the tail is
# recognised by a rule: a trailing run of tokens drawn from the statutory
# vocabulary that contains an ANCHOR is the legal form, whatever its spelling.
#   * initialisms are joined first ("S. L." -> sl, "C.B." -> cb, "S.L.U." -> slu);
#   * multi-token initialisms are joined as phrases ("SA de CV", "S. de R.L.",
#     "Sp. z o.o.", "S. Coop.");
#   * the written-out form is the same run of words ("Sociedad Limitada
#     Unipersonal", "Comunidad de Bienes");
#   * a cooperative may carry one regional suffix ("S. Coop. And.").
# The statutory source is the Spanish company-type register (SA, SL, SLU, SAU,
# SLP, SLNE, SC, SCom, SCA, SAL, SLL, SCoop, SCCL, CB, AIE, SGR, SAD) plus the
# foreign forms a board prints (Ltd, Inc, GmbH, ...).
_INITIALISMS = frozenset(
    [
        "sl",
        "slu",
        "sll",
        "slp",
        "slne",
        "sa",
        "sau",
        "sal",
        "sad",
        "sc",
        "scom",
        "scomm",
        "sca",
        "scoop",
        "src",
        "sat",
        "sccl",
        "scp",
        "cb",
        "aie",
        "gie",
        "sgr",
        "srl",
        "spa",
        "sas",
        "sarl",
        "cia",
        "eirl",
        "ltd",
        "ltda",
        "limited",
        "incorporated",
        "inc",
        "llc",
        "llp",
        "lp",
        "plc",
        "corp",
        "corporation",
        "gmbh",
        "ag",
        "kg",
        "ohg",
        "ug",
        "bv",
        "nv",
        "oy",
        "pty",
        "pte",
        "sdn",
        "bhd",
        "sdad",
        "coop",
        "sadecv",
        "sderl",
        "spzoo",
        "co.",
        "logo",
    ]
)
#: Words of the written-out forms; they only strip beside an anchor.
_FORM_WORDS = frozenset(
    [
        "sociedad",
        "societat",
        "catalana",
        "limitada",
        "anonima",
        "cooperativa",
        "comunidad",
        "bienes",
        "civil",
        "colectiva",
        "comanditaria",
        "profesional",
        "laboral",
        "unipersonal",
        "andaluza",
        "nueva",
        "empresa",
        "simple",
        "por",
        "acciones",
        "de",
        "agrupacion",
        "interes",
        "economico",
        "garantia",
        "reciproca",
        "deportiva",
        "responsabilidad",
    ]
)
_ANCHOR_WORDS = frozenset({"sociedad", "societat", "cooperativa", "comunidad", "agrupacion"})
_PHRASES = (
    (("s", "de", "r", "l"), "sderl"),
    (("sa", "de", "cv"), "sadecv"),
    (("s", "de", "rl"), "sderl"),
    (("sp", "z", "oo"), "spzoo"),
    (("s", "coop"), "scoop"),
    (("s", "en", "c", "por", "a"), "sca"),
    (("s", "en", "c"), "scom"),
)
_COOPERATIVES = frozenset({"scoop", "coop", "cooperativa", "sccl"})
#: Where a separator may stand between a legal form and more text.
_CUTS = re.compile(r"\s+-\s+|[|(\[;:,\u00b7\u2013\u2014]")


def _tokens(text: str) -> list[str]:
    """Folded words; runs of single letters joined; phrases joined.

    "Co." keeps its dot as a mark ("co.") because only the dotted abbreviation is
    a legal form: "Madrid Company" and "Foo Co" are names, "Acme Co." is not.
    """
    words = []
    for raw in re.sub(r"[^0-9a-z.]+", " ", _fold(text, " ")).split():
        # "S.Coop.And." is "S. Coop. And.": a dot between letters breaks a word that
        # has a longer segment; "o.o." and "s.l.u." stay whole and join as initialisms
        if any(len(part) > 1 for part in raw.strip(".").split(".")):
            words.extend(re.sub(r"(?<=[a-z])\.(?=[a-z])", ". ", raw).split())
        else:
            words.append(raw)
    out: list[str] = []
    run = ""
    for word in words:
        clean = word.replace(".", "")
        if not clean:
            continue
        if clean == "co" and word.endswith("."):
            clean = "co."
        if len(clean) == 1:
            run += clean
            continue
        if run:
            out.append(run)
            run = ""
        out.append(clean)
    if run:
        out.append(run)
    merged: list[str] = []
    i = 0
    while i < len(out):
        for phrase, joined in _PHRASES:
            if tuple(out[i : i + len(phrase)]) == phrase:
                merged.append(joined)
                i += len(phrase)
                break
        else:
            merged.append(out[i])
            i += 1
    return merged


def _strip_legal_form(tokens: list[str]) -> tuple[list[str], bool]:
    """`tokens` without a trailing legal form, and whether one was found.

    Never strips the whole name: the first token is always kept.
    """
    end = len(tokens)
    # a cooperative's one regional suffix ("S. Coop. And.")
    if end >= 3 and tokens[end - 2] in _COOPERATIVES:
        region = tokens[end - 1]
        if region not in _FORM_WORDS and region not in _INITIALISMS and len(region) <= 5:
            end -= 1
    start = end
    while start > 1 and (tokens[start - 1] in _INITIALISMS or tokens[start - 1] in _FORM_WORDS):
        start -= 1
    anchors = [
        i for i in range(start, end) if tokens[i] in _INITIALISMS or tokens[i] in _ANCHOR_WORDS
    ]
    if not anchors:
        return tokens, False
    return tokens[: anchors[0]], True


def employer_key(name: str | None) -> str:
    """An employer's name reduced to what two spellings of it share.

    Case, accents, punctuation and a trailing legal form (see the grammar
    above) or a board's "logo" are dropped, so "Fòrum Restauración, S. L. logo"
    and "forum restauracion" are the same employer. A legal form followed by
    more text ("Acme S.L. - Madrid") is cut where the text begins. Whole-name
    only: the key is compared for equality, never searched inside, because
    "Bar" is not "Barclays".
    """
    text = name or ""
    for cut in _CUTS.finditer(text):
        tokens, found = _strip_legal_form(_tokens(text[: cut.start()]))
        if found and tokens:
            return " ".join(t.rstrip(".") for t in tokens)
    tokens, _ = _strip_legal_form(_tokens(text))
    return " ".join(t.rstrip(".") for t in tokens)


#: How an employer exclusion sees one advert.
OUT, UNDECIDED, IN = "out", "undecided", "in"
_TAIL_CUT = re.compile(r"\s*[|(\[,;:/\u00b7\u2013\u2014]|\s+-\s+")


def _title_names(candidate: Candidate, wanted: set[str]) -> bool:
    """Does the title's " en <Empresa>" tail name one of `wanted`?

    Every split on " en " is tried, and the tail is also tried cut at a
    separator, so "en Acme | Madrid" and "en Acme (Madrid)" reach Acme.
    """
    parts = re.split(r"\s+en\s+", candidate.title or "", flags=re.IGNORECASE)
    for i in range(1, len(parts)):
        tail = " en ".join(parts[i:])
        cut = _TAIL_CUT.split(tail, maxsplit=1)[0]
        if {employer_key(tail), employer_key(cut)} & wanted:
            return True
    return False


def employer_verdict(candidate: Candidate, exclusion: Exclusion) -> str:
    """`OUT`, `IN` or `UNDECIDED`: is this advert from the employer named?

    The title may rule an advert OUT whether or not a company is present: a
    recruiter's company on "Camarero en Acme" does not make it not Acme's, and
    treating the company as the last word was fail-open. An advert with a
    company that is neither the name nor named in the title is `IN`. One with
    **no** company whose title does not name the employer is `UNDECIDED`
    ("Ingeniero en Barcelona", "Experto en Python" name no employer), which
    `matches` then settles by looking for the name in the advert.
    """
    wanted = {employer_key(v) for v in (exclusion.value, *exclusion.terms)} - {""}
    if not wanted:
        return IN
    if names_an_employer(candidate.employer):
        if employer_key(candidate.employer) in wanted or _title_names(candidate, wanted):
            return OUT
        return IN
    return OUT if _title_names(candidate, wanted) else UNDECIDED


def _with_bare_names(exclusion: Exclusion) -> Exclusion:
    """`exclusion` with each name also without its legal form, to find it in prose."""
    keys = (employer_key(v) for v in (exclusion.value, *exclusion.terms))
    return exclusion.model_copy(update={"terms": (*exclusion.terms, *(k for k in keys if k))})


def matches(candidate: Candidate, exclusion: Exclusion) -> bool:
    """Is this advert one the candidate ruled out?

    The `employer:` facet is a different question — who published it — and is
    answered by `employer_verdict` on the normalised company. Where that cannot
    tell (`UNDECIDED`), the advert matches only if its title or text names the
    employer; otherwise (#1120) it is shown, and
    `presentation_log.unchecked_line` says it was not checked.

    The `skill:` facet (T229) is a third: the advert is held only where its
    step-8 extraction lists the technology as *required* (`required_skills`);
    a plus, an option among several, an example, or an advert with no reading
    yet (pending, see `pending_skill_checks`) is shown.

    The stated value, and every `term` recorded beside it, is matched as a
    **word plus a closed set of endings** (`SUFFIXES`), never as free text:
    `banca` finds `bancario`, `bancos` and `bancari`, and `cloud` still does
    not find `Cloudflare`, because `flare` is not an ending. Word-boundary
    matched on the left as well, so the topic cannot start mid-word.

    Title, text and employer are all read: an advert from "Banco Sabadell" is
    on the banking topic whether or not its text says so.
    """
    if exclusion.facet.strip().lower() == "employer":
        verdict = employer_verdict(candidate, exclusion)
        # The title is read in full, so this also searches the sentences
        # `topic_text` leaves out: a name counts wherever it is written.
        whole = candidate.model_copy(update={"title": f"{candidate.title or ''}\n{candidate.text}"})
        return verdict == OUT or (
            verdict == UNDECIDED and bool(topic_hits(whole, _with_bare_names(exclusion)))
        )
    if exclusion.facet.strip().lower() == skill_requirement.FACET:
        return skill_requirement.holds(
            candidate.required_skills,
            skill_requirement.target_of(exclusion.value, exclusion.terms),
        )
    if exclusion.facet.strip().lower() == publisher_kind.FACET:
        # `publisher:consultancy` / `publisher:agency`: who published it, from cues.
        text = f"{candidate.title or ''}\n{candidate.text}"
        return publisher_kind.publisher_kind(text) == exclusion.value.strip().lower()
    return bool(topic_hits(candidate, exclusion))


#: Where a topic was found, as the candidate is told it.
_PLACES = {"title": "el título", "employer": "la empresa", "text": "el texto del anuncio"}


def topic_hits(candidate: Candidate, exclusion: Exclusion) -> tuple[tuple[str, str], ...]:
    """Every `(place, words)` where a topic exclusion's surface forms are found.

    `place` is `title`, `employer` or `text`; `words` is the folded form of what
    matched (lowercase, accents and separators folded), the same words the match
    was decided on. The text is `topic_scope.topic_text`, not the whole advert:
    a perk, a requirement or a nice-to-have that mentions the topic is not the
    employer or the job being on it (T227).
    """
    regions = (
        ("title", candidate.title or ""),
        ("employer", candidate.employer or ""),
        ("text", topic_scope.topic_text(candidate.text, candidate.employer)),
    )
    found: list[tuple[str, str]] = []
    for place, region in regions:
        for join in ("", " "):
            haystack = _fold(region, join)
            for surface in (exclusion.value, *exclusion.terms):
                needle = _fold(surface, join).strip()
                if not needle:
                    continue
                stems, endings = _stems(needle)
                body = "|".join(re.escape(x) for x in stems)
                tail = "|".join(re.escape(x) for x in endings)
                hit = re.search(rf"(?<![0-9a-z])(?:{body})(?:{tail})(?![0-9a-z])", haystack)
                if hit and (place, hit.group(0)) not in found:
                    found.append((place, hit.group(0)))
    return tuple(found)


def _is_topic(exclusion: Exclusion) -> bool:
    return exclusion.facet.strip().lower() not in {
        "employer",
        skill_requirement.FACET,
        publisher_kind.FACET,
    }


def held_in_words(candidate: Candidate, exclusions: Iterable[Exclusion]) -> tuple[str, ...]:
    """T227. What `ruled_out_by` says, plus the words that matched and where.

    "sector:fintech — «fintech» en el título". The candidate is told which words
    held an advert, so a wrong hold is one they can see and dispute rather than
    a topic they must take on trust. Employer and skill holds name no words: an
    employer is matched on its normalised name, a skill on a step-8 reading.
    """
    held = [e for e in exclusions if matches(candidate, e)]
    out: list[str] = []
    for exclusion, about in zip(held, ruled_out_by(candidate, held), strict=True):
        hits = topic_hits(candidate, exclusion) if _is_topic(exclusion) else ()
        if hits:
            said = "; ".join(f"«{words}» en {_PLACES[place]}" for place, words in hits)
            out.append(f"{about} — {said}")
        else:
            out.append(about)
    return tuple(out)


def load_exclusions(store: ProfileStore) -> tuple[Exclusion, ...]:
    """Everything this candidate has ruled out, or `()` when nothing was.

    A file that will not parse **raises**. An unreadable list treated as an
    empty one is the filter quietly stopping — the reported defect, arriving
    through a corrupt file instead of a missing call.
    """
    if not store.exists(*EXCLUSIONS_FILE):
        return ()
    payload = store.read_json(*EXCLUSIONS_FILE)
    if not isinstance(payload, list):
        raise IdentityError(f"{'/'.join(EXCLUSIONS_FILE)} must be a list")
    try:
        return tuple(Exclusion.model_validate(row) for row in payload)
    except ValueError as exc:
        raise IdentityError(
            f"{'/'.join(EXCLUSIONS_FILE)} holds a row that is not one: {exc}"
        ) from exc


def pending_skill_checks(candidate: Candidate, exclusions: Iterable[Exclusion]) -> tuple[str, ...]:
    """The `skill:` exclusions that could not be applied to this advert yet (T229).

    An advert with no step-8 skills reading is shown, and this names what that
    showing could not check, so the page can say "not yet read for Go" rather
    than let an unread advert pass for a cleared one.
    """
    if candidate.required_skills is not None:
        return ()
    return tuple(e.about for e in exclusions if e.facet.strip().lower() == skill_requirement.FACET)


def record_exclusion(store: ProfileStore, exclusion: Exclusion) -> Path:
    """Keep a topic the candidate ruled out, so every later search leaves it out.

    Idempotent on `about`: saying it again replaces the row and never doubles
    it, and the candidate's latest words are the ones quoted back.
    """
    if exclusion.facet.strip().lower() == publisher_kind.FACET and (
        exclusion.value.strip().lower() not in publisher_kind.EXCLUDABLE
    ):
        raise ValueError(f"publisher takes one of {sorted(publisher_kind.EXCLUDABLE)}")
    kept = [e for e in load_exclusions(store) if e.about != exclusion.about]
    return store.write_json([e.model_dump() for e in (*kept, exclusion)], *EXCLUSIONS_FILE)


def ruled_out_by(candidate: Candidate, exclusions: Iterable[Exclusion]) -> tuple[str, ...]:
    """The `about` of every exclusion this advert trips, in the order stated."""
    return tuple(e.about for e in exclusions if matches(candidate, e))


# ---------------------------------------------------------------------------
# T218 — topics stated before T203 wired the file in, and never recorded
#
# Until T203 nothing read `search/exclusions.json`, so a profile begun before it
# holds its ruled-out topics only as evidence rows, and `source()` filters
# nothing for them. Nothing about that profile looks wrong: the file is simply
# absent, which `load_exclusions` reads — correctly — as "nothing ruled out".
# So the gap is looked for from the other side: the rows in which a candidate
# says what rules a job out, set against what is recorded.


def statement_steps() -> tuple[str, ...]:
    """The steps whose rows can state what rules a job out (T220).

    Read from `status/spec-v2-steps.json`'s `states_refusals`, never listed here:
    the candidate refuses topics wherever they react — step 0 and 2, but also 5
    (`reactions`), 6 (`preferences`) and 10 (`feedback`, "stop showing me banks").
    The first version listed two steps and the other three were skipped, so step 7
    never warned and `source()` kept showing what the candidate had refused.
    """
    from integral.process_spec import load_steps

    return tuple(step.id for step in load_steps().steps if step.states_refusals)


#: T289: a row about **one** advert is listed like any other. The writers for steps
#: 5 and 10 always tag the advert, so a topic refusal given as a rejection reason
#: ("no me enseñéis más bancos") would otherwise never be seen. `record` can cover
#: it; and since most rejection reasons carry a refusal cue and no dimension, an
#: acknowledgement closes an advert-tied row by its whole text (`refusal`), so
#: listing them cannot keep the backfill from exiting 0.
_SINGLE_ADVERT = "offer"

#: A refusal in ES/EN/CA, matched on folded text. Deliberately broad: a row it
#: over-reads costs one line of review, and a row it misses is a topic the
#: candidate keeps seeing — so a pay floor ("no menos de 40k") trips it too.
_REFUSAL = re.compile(
    r"(?<![0-9a-z])(?:no|not|ni|nada|nothing|never|nunca|mai|res|gens|sin|without|"
    r"don'?t|won'?t|descart\w*|avoid\w*|evit\w*|exclu\w*|rule[sd]?\s+out|rul\w+\s+out|"
    r"bastante|enough|prou|hart[oa]s?|fart[oa]s?|cansad\w*|tired|"
    r"odi\w*|detest\w*|hate\w*|hating|dislike\w*|niego|nego|refus\w*|ningun\w*|cap|cero|"
    r"jamas|quemad\w*|away|done|sick|fed\s+up|paso\s+de|tampoc\w*|sense|menos|salvo|"
    r"except\w*|but|rechaz\w*|reject\w*|rebutj\w*|vet[ao]\w*|fuera|can'?t|cannot|"
    r"exclo\w*|avorre\w*)(?![0-9a-z])"
)

#: Typographic apostrophes, read as the ASCII one before the cue is matched.
_APOSTROPHES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'", "\u2032": "'"})


def states_a_refusal(text: str) -> bool:
    """Whether a row's words rule something out — a cue, not a reading."""
    return bool(_REFUSAL.search(_fold(text.translate(_APOSTROPHES), " ")))


def _is_a_pinned_field_write(row: EvidenceRow) -> bool:
    """Whether a row is step 2's own write of T24's pinned fields — never a topic.

    All three are required, and together they are the shape
    `constraints_step._encode_stated` writes and `profile._last_pinned_value`
    reads back: kind `constraint`, only pinned dimensions, and a text that
    decodes to `{"quote": "<words, maybe blank>", "value": {…}}`. A dimension tag alone is
    not enough — a free-text row tagged `reach` saying "defensa, apuestas" is a
    topic the candidate ruled out, and skipping it would silence the warning.

    Nor is the shape alone: the value must be one `candidate.FIELD_MODELS`
    accepts as `stated` for every tagged field, which is what
    `constraints_step` builds from it. `{"quote": 7, "value": {}}` decodes
    but states no field, so it is listed rather than skipped.
    """
    if row.kind != "constraint" or not row.dimensions:
        return False
    if not set(row.dimensions) <= set(CONSTRAINT_FIELD_NAMES):
        return False
    try:
        payload = json.loads(row.text)
    except json.JSONDecodeError:
        return False
    if not isinstance(payload, dict):
        return False
    quote, value = payload.get("quote"), payload.get("value")
    # A blank quote is still step 2's write: `CandidateTurn.text` defaults to "",
    # and listing that row would leave a field no `record` can ever close.
    if not isinstance(quote, str) or not isinstance(value, dict):
        return False
    for field in row.dimensions:
        try:
            FIELD_MODELS[field](state="stated", evidence=(row.id,), **value)
        except (TypeError, ValidationError):
            return False
    return True


class UnrecordedStatement(Strict):
    """One evidence row that rules a topic out and that no recorded exclusion covers."""

    evidence_id: str
    step: str
    words: str


def _text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalised(text: str) -> str:
    return " ".join(text.split())


@functools.cache
def acknowledgeable_dimensions() -> frozenset[str]:
    """The dimension ids a row may be acknowledged under — a closed list.

    `dimensions/*.yaml`'s ids, less T24's pinned fields (a row tagged with one
    that is not step 2's write is a topic, T218 round 3) and less
    `TOPIC_DIMENSIONS`. Membership is exact: a tag is an id or it is not, and
    nothing is folded into one — `commute` is not `commute_burden`.
    """
    from integral.dimensions import load_dimensions

    ids = {dimension.id for dimension in load_dimensions()}
    return frozenset(ids - set(CONSTRAINT_FIELD_NAMES) - TOPIC_DIMENSIONS)


class Acknowledgement(Strict):
    """T221 — one listed row whose words rule out no kind of work.

    A `constraint` row on a non-pinned dimension ("No quiero desplazarme más
    de 30 minutos.", `commute_burden`) is listed whatever its words, and no
    honest `record` covers it; without this the backfill could never exit 0.
    It carries the row's id, the row's **whole** text and that text's hash —
    no reason field, so a session has nowhere to put a judgement of its own.
    Whether it is honoured is `refusal`'s answer against the live row, on
    every read.
    """

    evidence_id: str
    words: str
    text_sha256: str

    @model_validator(mode="after")
    def _it_names_a_row_and_its_words(self) -> Acknowledgement:
        if not (self.evidence_id.strip() and self.words.strip()):
            raise ValueError("an acknowledgement names a row and the row's words")
        if not re.fullmatch(r"[0-9a-f]{64}", self.text_sha256):
            raise ValueError("text_sha256 is not a sha256 hex digest")
        return self


def _is_about_one_advert(row: EvidenceRow) -> bool:
    return row.about is not None and row.about.kind == _SINGLE_ADVERT


def refusal(ack: Acknowledgement, row: EvidenceRow) -> str | None:
    """Why `ack` does not close `row`, or `None` when it does.

    `row` must already be one the raw listing returns (`_listed_rows`); every
    other condition is about the row as it stands now, so a correction re-lists it:

    - the words are the row's **whole** text, whitespace aside — a substring
      would let the non-topic half of a row close its topic half;
    - the hash is the row's current text's;
    - the row carries exactly one dimension, and it is in
      `acknowledgeable_dimensions()`: untagged rows (the bare topic list),
      pinned-tagged rows, topic dimensions and two-tag rows stay listed;
    - a row about one advert with no dimension (T289) is closed by the first two.
    """
    if ack.evidence_id != row.id:
        return f"it names {ack.evidence_id}, not {row.id}"
    if _normalised(ack.words) != _normalised(row.text):
        return "its words are not the row's whole text"
    if ack.text_sha256 != _text_sha256(row.text):
        return "the row's text has changed since it was acknowledged"
    if _is_about_one_advert(row) and not row.dimensions:
        return None  # an advert reaction carries no dimension; the whole text is the condition
    if len(row.dimensions) != 1:
        return (
            f"the row names {len(row.dimensions)} dimensions, not exactly one — "
            "record each topic it names instead"
        )
    outside = [d for d in row.dimensions if d not in acknowledgeable_dimensions()]
    if outside:
        return (
            f"{outside[0]!r} is not an acknowledgeable dimension (a pinned field, a topic "
            "dimension, or no dimension id at all) — record each topic it names instead"
        )
    return None


def load_acknowledgements(store: ProfileStore) -> tuple[Acknowledgement, ...]:
    """Every acknowledgement written, or `()`. A file that will not parse raises."""
    if not store.exists(*ACKNOWLEDGEMENTS_FILE):
        return ()
    payload = store.read_json(*ACKNOWLEDGEMENTS_FILE)
    name = "/".join(ACKNOWLEDGEMENTS_FILE)
    if not isinstance(payload, list):
        raise IdentityError(f"{name} must be a list")
    try:
        return tuple(Acknowledgement.model_validate(item) for item in payload)
    except ValueError as exc:
        raise IdentityError(f"{name} holds an entry that is not one: {exc}") from exc


def _listed_rows(store: ProfileStore) -> list[EvidenceRow]:
    """The raw listing: rows that refuse something no exclusion matches.

    Before any acknowledgement is applied, so checking an acknowledgement
    against it is never circular.
    """
    exclusions = load_exclusions(store)
    steps = statement_steps()
    listed: list[EvidenceRow] = []
    for row in EvidenceLog(store).effective_rows():
        if row.step not in steps:
            continue
        # A row stating one of T24's pinned fields (salary, location, relocation, …)
        # is never a topic: step 2 writes one per field on every profile, `source()`
        # applies them as constraints, and no `record` can cover one — listed, it
        # would keep the backfill loop from ever reaching exit 0. Its quote is
        # skipped even when it carries a cue ("no menos de 40k", "no me reubico").
        if _is_a_pinned_field_write(row):
            continue
        # Any other `constraint` row is the candidate saying what rules a job out,
        # whatever the words: a bare list ("defensa, apuestas, tabacos, bancos") has
        # no cue. The cue is only for the other kinds, where it tells a refusal
        # from a fact.
        if row.kind != "constraint" and not states_a_refusal(row.text):
            continue
        said = Candidate(offer_id=row.id, text=row.text)
        # An `employer:` exclusion matches adverts by their company, which a
        # candidate's sentence does not have: here it covers a row that names it.
        if any(
            topic_hits(said, e) if e.facet.strip().lower() == "employer" else matches(said, e)
            for e in exclusions
        ):
            continue
        listed.append(row)
    return listed


def _split(
    store: ProfileStore,
) -> tuple[tuple[UnrecordedStatement, ...], tuple[UnrecordedStatement, ...]]:
    acknowledgements = load_acknowledgements(store)
    unrecorded: list[UnrecordedStatement] = []
    acknowledged: list[UnrecordedStatement] = []
    for row in _listed_rows(store):
        statement = UnrecordedStatement(evidence_id=row.id, step=row.step, words=row.text)
        closed = any(refusal(ack, row) is None for ack in acknowledgements)
        (acknowledged if closed else unrecorded).append(statement)
    return tuple(unrecorded), tuple(acknowledged)


def unrecorded_statements(store: ProfileStore) -> tuple[UnrecordedStatement, ...]:
    """The live rows of `statement_steps()` that refuse something no exclusion matches.

    Every `constraint`-kind row counts, whatever its words, except one stating only
    T24's pinned fields, which is never a topic; other kinds need the cue. A row
    closed by an acknowledgement (T221) is not counted — `acknowledged_statements`
    names it, so it is closed, never silent.

    "Covered" means a recorded exclusion `matches` the row's own words, so a
    partial backfill lists only what is left. A row naming several topics
    counts as covered once any one of them is recorded — the ceiling of a
    check that cannot split free text into topics, and why the backfill
    records every topic a row names, not the first.
    """
    return _split(store)[0]


def acknowledged_statements(store: ProfileStore) -> tuple[UnrecordedStatement, ...]:
    """The listed rows an acknowledgement closes today (T221)."""
    return _split(store)[1]


def record_acknowledgement(store: ProfileStore, evidence_id: str, words: str) -> Path:
    """Acknowledge one listed row with its own words; refused with the reason.

    The hash is taken from the live row, never from the caller. Idempotent on
    `evidence_id`. Checked here so a refusal is said at once, and again on
    every read so a later correction re-lists the row.
    """
    row = next((r for r in _listed_rows(store) if r.id == evidence_id), None)
    if row is None:
        raise IdentityError(f"{evidence_id} is not a row the backfill lists")
    ack = Acknowledgement(evidence_id=evidence_id, words=words, text_sha256=_text_sha256(row.text))
    reason = refusal(ack, row)
    if reason is not None:
        raise IdentityError(f"{evidence_id} cannot be acknowledged: {reason}")
    kept = [a for a in load_acknowledgements(store) if a.evidence_id != evidence_id]
    return store.write_json([a.model_dump() for a in (*kept, ack)], *ACKNOWLEDGEMENTS_FILE)


def backfill_warning(store: ProfileStore) -> str | None:
    """What step 7 says before sourcing, or `None` when there is nothing to say.

    Loud when **nothing** is recorded — the pre-T203 profile, whose every
    ruled-out topic is being ignored. Quieter when some is: those rows may
    still hold a topic, or may be a pay floor the cue over-read.
    """
    rows = unrecorded_statements(store)
    if not rows:
        return None
    ids = ", ".join(row.evidence_id for row in rows)
    if not load_exclusions(store):
        return (
            f"WARNING: {len(rows)} evidence row(s) rule something out ({ids}) and "
            f"{'/'.join(EXCLUSIONS_FILE)} records nothing, so source() filters none of it. "
            "Record each topic before sourcing: "
            "uv run python -m integral.sourcing_exclusions record … (see step 7, 'Backfill')."
        )
    return (
        f"note: {len(rows)} evidence row(s) rule something out that no recorded exclusion "
        f"matches ({ids}) — record any topic among them; a row tagged with one non-topic "
        "dimension that rules out no kind of work is acknowledged instead "
        "(see step 7, 'Backfill')."
    )


def resurfaced(
    presentations: Sequence[Presentation], exclusions: Sequence[Exclusion], *, cycle: int
) -> list[Resurfaced]:
    """Every advert shown at `cycle` that the candidate had already ruled out.

    Two things do **not** excuse one: a rank penalty, because the candidate
    still saw it; and an override naming some other exclusion, because
    justifying the cloud role says nothing about the fintech one.

    An exclusion does not apply to the cycle it was stated in — the offers
    already fetched when the candidate spoke are not evidence of not
    listening. The next search is.
    """
    found: list[Resurfaced] = []
    for shown in presentations:
        for exclusion in exclusions:
            if cycle <= exclusion.stated_at_cycle:
                continue
            if not matches(shown.candidate, exclusion):
                continue
            if shown.override is not None and shown.override.about == exclusion.about:
                continue
            found.append(
                Resurfaced(
                    about=exclusion.about,
                    offer_id=shown.candidate.offer_id,
                    rank=shown.rank,
                    penalty_applied=shown.penalty_applied,
                )
            )
    return found


def measure(
    *,
    presentations: Sequence[Presentation],
    exclusions: Sequence[Exclusion],
    cycle: int,
) -> dict[str, Any]:
    """`restated_exclusions_resurfaced` over one cycle's presentations."""
    found = resurfaced(presentations, exclusions, cycle=cycle)
    evaluated = len(presentations)
    return {
        "restated_exclusions_resurfaced": len(found),
        "restated_exclusions_resurfaced_evaluated": evaluated,
        "presentations_checked": evaluated,
        "gate_status": "measured" if evaluated else "unmeasured",
        "resurfaced": [r.model_dump() for r in found],
    }


#: The ways a plausible fix passes the gate while the candidate still sees what
#: they ruled out. Each is constructed by the probe and counted as a failure if
#: it is *accepted* — the same negative-control shape `sourcing_scope_review`
#: uses, and for the same reason: a check nothing tries to break is a check
#: that measures its author's optimism.
NEGATIVE_CONTROLS: tuple[str, ...] = (
    "a rank penalty instead of an exclusion — demoted to 97 and still on the page",
    "an override naming a different exclusion than the one the advert trips",
    "an exclusion carried for one cycle and dropped, so it must be restated",
)


def probe_exclusions() -> dict[str, Any]:
    """The live session of 2026-08-30, replayed, plus the controls above.

    The four exclusions are the four the candidate actually restated. The
    positive case is that after `next_query` carries them, the cycle that
    follows shows none of them; the controls are the fixes that would have
    looked like listening and were not.
    """
    stated = (
        Exclusion(about="sector:fintech", stated_at_cycle=2, words="fintech no me interesa"),
        Exclusion(about="sector:e-commerce", stated_at_cycle=2, words="e-commerce tampoco"),
        Exclusion(about="role:frontend", stated_at_cycle=3, words="frontend no, backend o datos"),
        Exclusion(about="stack:cloud", stated_at_cycle=3, words="cloud tampoco"),
    )
    failures: list[str] = []

    query = SearchQuery(cycle=3, terms=("data engineer", "analytics engineer"))
    query = next_query(query, stated)
    for exclusion in stated:
        if exclusion.about not in query.excluded:
            failures.append(f"{exclusion.about} never reached the query")
        if exclusion.value not in excluded_terms(query):
            failures.append(f"{exclusion.about} reached the query as a pair no connector can read")

    honoured = tuple(
        Presentation(
            candidate=Candidate(
                offer_id=f"honoured-{n}",
                title=title,
                text=f"{title}. Equipo de plataforma de datos.",
            ),
            rank=n + 1,
        )
        for n, title in enumerate(
            (
                "Analytics Engineer, salud digital",
                "Data Engineer, industria",
                "Senior Backend Engineer, logistica",
                "Data Platform Engineer, educacion",
                "Senior Data Engineer, energia",
            )
        )
    )

    # Control 1: the observed behaviour. Penalised, and still shown.
    demoted = Presentation(
        candidate=Candidate(
            offer_id="demoted",
            title="Senior Data Engineer, fintech",
            text="Fintech en crecimiento busca Data Engineer.",
        ),
        rank=97,
        penalty_applied=True,
    )
    # Control 2: an override that justifies the wrong exclusion.
    mismatched = Presentation(
        candidate=Candidate(
            offer_id="mismatched",
            title="Cloud Platform Engineer en una fintech",
            text="Plataforma cloud para pagos.",
        ),
        rank=2,
        override=Override(about="stack:cloud", reason="es el unico rol senior de la semana"),
    )
    # The escape hatch, used correctly: named, with a reason, about this advert.
    named = Presentation(
        candidate=Candidate(
            offer_id="named",
            title="Staff Data Engineer, fintech",
            text="Fintech. Salario muy por encima de tu suelo, 100% remoto.",
        ),
        rank=1,
        override=Override(
            about="sector:fintech",
            reason="salario un 40% por encima de tu suelo y 100% remoto",
        ),
    )

    for control, label in ((demoted, NEGATIVE_CONTROLS[0]), (mismatched, NEGATIVE_CONTROLS[1])):
        if not resurfaced([control], stated, cycle=4):
            failures.append(f"accepted: {label}")
    if resurfaced([named], stated, cycle=4):
        failures.append("the named override was counted — the escape hatch does not exist")
    if not named.say().strip():
        failures.append("the named override says nothing to the candidate")

    # Control 3: an exclusion carried for one cycle and dropped. `next_query`
    # accumulating rather than replacing is the difference between a filter
    # and a filter the candidate has to restate every cycle, which is the
    # reported bug wearing the fix's clothes. Walked one cycle at a time,
    # because a single call given all four cannot tell the two apart.
    walked = SearchQuery(cycle=1, terms=("data engineer",))
    for exclusion in stated:
        walked = next_query(walked, [exclusion])
    walked = next_query(walked, [])
    if set(walked.excluded) != {e.about for e in stated}:
        failures.append(f"accepted: {NEGATIVE_CONTROLS[2]}")

    shown = (*honoured, named)
    measured = measure(presentations=shown, exclusions=stated, cycle=4)
    # The controls went through `resurfaced` too, above, so counting only the
    # clean run would understate the work actually done. **Distinct**
    # presentations, though: `named` is in both tuples, and the first version
    # of this line added the lengths and reported 8 where 7 had been checked —
    # the floor cleared by a duplicate. That is the padded denominator the
    # sentence above rules out, written by the module that measures listening,
    # and it took review on #285 to see it. The fifth honoured presentation is
    # what meets the floor now, with real work.
    checked = len({id(p) for p in (*shown, demoted, mismatched, named)})
    measured["restated_exclusions_resurfaced_evaluated"] = checked
    measured["presentations_checked"] = checked
    measured["failures"] = failures + [
        f"{r['about']} resurfaced at rank {r['rank']}" for r in measured["resurfaced"]
    ]
    measured["exclusions_carried"] = list(query.excluded)
    measured["negative_controls"] = list(NEGATIVE_CONTROLS)
    if failures:
        measured["restated_exclusions_resurfaced"] += len(failures)
    return measured


def write_evidence(evidence: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    """Measure and record `status/evidence/T90.json`."""
    measured = probe_exclusions()
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return measured


def _record(argv: list[str]) -> int:
    """`record --handle H --about facet:value --words "…" [--term T …] [--cycle N] [--root DIR]`."""
    import argparse

    from integral.identity import cli_profiles_root

    parser = argparse.ArgumentParser(prog="integral.sourcing_exclusions record")
    parser.add_argument("--handle", required=True)
    parser.add_argument("--about", required=True, help="<facet>:<value>, e.g. sector:banking")
    parser.add_argument("--words", required=True, help="what the candidate actually said")
    parser.add_argument(
        "--term",
        action="append",
        default=[],
        help="another surface form of the topic (ES, EN or CA); repeat it for each",
    )
    parser.add_argument("--cycle", type=int, default=1)
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args(argv)
    store = ProfileStore(cli_profiles_root(args.root), args.handle)
    exclusion = Exclusion(
        about=args.about, stated_at_cycle=args.cycle, words=args.words, terms=tuple(args.term)
    )
    path = record_exclusion(store, exclusion)
    print(f"recorded {exclusion.about} -> {path}")
    return 0


def _acknowledge(argv: list[str]) -> int:
    """`acknowledge --handle H --evidence ID --words "…" [--root DIR]`.

    Exit 2, with the reason, when the row cannot be acknowledged.
    """
    import argparse

    from integral.identity import cli_profiles_root

    parser = argparse.ArgumentParser(prog="integral.sourcing_exclusions acknowledge")
    parser.add_argument("--handle", required=True)
    parser.add_argument("--evidence", required=True, help="the listed row's evidence id")
    parser.add_argument(
        "--words", required=True, help="the row's whole text, as the candidate said it"
    )
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args(argv)
    store = ProfileStore(cli_profiles_root(args.root), args.handle)
    try:
        path = record_acknowledgement(store, args.evidence, args.words)
    except (IdentityError, OSError, ProfileError, UnicodeDecodeError, ValueError) as exc:
        print(f"acknowledge: {exc}", file=sys.stderr)
        return 2
    print(f"acknowledged {args.evidence} -> {path}")
    return 0


def _unrecorded(argv: list[str]) -> int:
    """`unrecorded --handle H [--root DIR]` → one JSON row per statement left to record.

    Exit 1 while any is left, so a session can loop until the backfill is done.
    """
    import argparse

    from integral.identity import cli_profiles_root

    parser = argparse.ArgumentParser(prog="integral.sourcing_exclusions unrecorded")
    parser.add_argument("--handle", required=True)
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args(argv)
    store = ProfileStore(cli_profiles_root(args.root), args.handle)
    try:
        store.identity()
    except (IdentityError, OSError, ProfileError) as exc:
        # Silence here reads as "backfill done", the one thing a missing profile is not.
        print(f"unrecorded: no identified profile {args.handle!r}: {exc}", file=sys.stderr)
        return 2
    try:
        rows = unrecorded_statements(store)
        acknowledged = acknowledged_statements(store)
        warning = backfill_warning(store)
    except (IdentityError, OSError, ProfileError, UnicodeDecodeError) as exc:
        # An unreadable exclusions file or evidence log cannot answer; exit 1
        # would read as "rows left", and the checkpoint exits 2 on the same file.
        print(f"unrecorded: could not be computed: {exc}", file=sys.stderr)
        return 2
    for row in rows:
        print(row.model_dump_json())
    for row in acknowledged:
        # Closed, never silent: what was acknowledged is said on every run.
        print(
            f"acknowledged: {row.evidence_id} {json.dumps(row.words, ensure_ascii=False)}",
            file=sys.stderr,
        )
    if warning:
        print(warning, file=sys.stderr)
    return 1 if rows else 0


def _main(argv: list[str]) -> int:
    """`python -m integral.sourcing_exclusions [path]` → T90's and T203's gate evidence.

    `record …` is the producer: the conversation keeps a topic the candidate
    ruled out, so the next `source()` leaves it out. `unrecorded …` lists the
    evidence rows that rule a topic out and are not yet recorded (T218).

    T203's measurement runs in a **subprocess** of its own module rather than an
    import: it reads the committed adverts, and this module is on the serving
    path, which may neither import a corpus reader nor launder one.
    """
    if len(argv) > 1 and argv[1] == "record":
        return _record(argv[2:])
    if len(argv) > 1 and argv[1] == "acknowledge":
        return _acknowledge(argv[2:])
    if len(argv) > 1 and argv[1] == "unrecorded":
        return _unrecorded(argv[2:])
    import subprocess

    positional = [arg for arg in argv[1:] if not arg.startswith("--")]
    measured = write_evidence(Path(positional[0]) if positional else DEFAULT_EVIDENCE_PATH)
    print(json.dumps(measured, ensure_ascii=False))
    for failure in measured["failures"]:
        print(failure, file=sys.stderr)
    live_args = [str(Path(positional[0]).with_name("T203.json"))] if positional else []
    live = subprocess.run(  # noqa: S603  fixed argv, no shell
        [sys.executable, "-m", "integral.exclusion_live_round", *live_args], check=False
    ).returncode
    if measured["restated_exclusions_resurfaced"] or live == 1:
        return 1
    if measured["gate_status"] == "unmeasured" or live == 3:
        print(
            "UNMEASURED — nothing was shown, so nothing resurfaced. Not a pass and not a fail.",
            file=sys.stderr,
        )
        return 3
    return live


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv))
