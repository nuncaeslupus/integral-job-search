"""T45 — per-advert generation: a CV and a letter built *out of* store entries.

The gate is `cv_generation_traceability == 1.0`, and the design choice that
makes it mean something is structural rather than procedural: **the document is
assembled from store entries, so a claim cannot exist without one.** A generator
that free-writes prose and then tries to trace it afterwards has the failure
mode this task exists to prevent — it can always produce a plausible citation
for a sentence it invented. This one can only emit a line it rendered from an
entry, and `traceability` re-renders every entry from the store and requires the
line back byte-for-byte.

That leaves exactly one way for the metric to drop, and it is the real one: a
line appears in a finished document that no manifest row backs. Whether it got
there from a model, a hand edit, or a later feature, the measurement reads the
file on disk rather than the object that wrote it, so it sees the line.

**Scaffolding is a closed vocabulary.** Headings, blank lines, and the handful
of connective sentences in `_SCAFFOLD` carry no candidate facts, so they are not
claims. Everything else in a `.md` file under the version directory is a claim
and must be in the manifest. This is what stops "not a claim" from becoming a
place to hide one: the exemption list is fixed here, in code, and a new sentence
is a claim until somebody adds it to `_SCAFFOLD` in a diff a reviewer sees.

**Mirroring is bounded by the store.** `asks` is what the advert wants, supplied
by the caller that read the advert. An ask is echoed only when a store entry
already holds it; the rest are `gaps` in the manifest — a report *to the
candidate*, never a line in the document. Borrowing a phrase over ground the
candidate does not hold is a lie with good vocabulary, and the cheapest place to
make that impossible is here, where the phrase would have to be written.

**Nothing is overwritten.** A regeneration writes `v<N+1>`. An earlier version
may already be with an employer, and a candidate has to be able to answer a
question about their own application. There is no cap on versions: the
candidate decides how many rounds a document needs (owner, 2026-10-16).
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from integral.claim_trace import entry_defects
from integral.cv_store import (
    OPEN_END_WORDS,
    SCALAR_FIELDS,
    Certification,
    ConversationTurn,
    CVMaster,
    Education,
    Episode,
    Experience,
    LanguageEntry,
    Skill,
    SourcedEntry,
    SourcedText,
    _atomic_write_json,
    _atomic_write_text,
    write_master,
)
from integral.generated_index import refresh_index
from integral.identity import ProfileStore, create_profile, file_safe
from integral.profile import EvidenceLog
from integral.voice import (
    VoiceApplied,
    VoicePreference,
    VoiceUnreadable,
    applied,
    contains_invisible,
    notice,
    stored_preferences,
    unreadable_preferences,
    violations,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T45.json"

SCHEMA_VERSION: Literal[1] = 1

_VERSION_DIR = re.compile(r"^v(\d+)$")

# The only lines in a generated document that are not claims. Closed on purpose
# — see the module docstring. Every one of these is true of any candidate and
# names no fact about this one.
_SCAFFOLD: frozenset[str] = frozenset(
    {
        "Dear hiring team,",
        "Here is what I would bring to this role, and where it comes from:",
        "I would be glad to talk it through.",
        "Kind regards,",
    }
)

# Sections that go on a CV regardless of the advert. You do not omit your own
# job history to suit a posting; what selection decides is which *skills* to
# lead with, which is where the omissions below are recorded.
_ALWAYS: tuple[str, ...] = ("headline", "experience", "education", "languages")
_SELECTED: tuple[str, ...] = ("skills", "certifications")
# Every section a claim can be rendered from. `headline` is in it deliberately:
# it is candidate-written prose about the candidate, which is a claim whatever
# it is typeset as.
_CLAIMABLE: tuple[str, ...] = (*_ALWAYS, *_SELECTED)

_HEADINGS: dict[str, str] = {
    "headline": "Summary",
    "experience": "Experience",
    "education": "Education",
    "skills": "Skills",
    "certifications": "Certifications",
    "languages": "Languages",
}


class GenerationError(Exception):
    """A generation was refused — for instance, a version that already exists."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Claim(Strict):
    """One line of a generated document, and the store entry it was rendered from.

    `section` + `entry_index` locate the entry; `text` is what the entry renders
    to. The measurement re-renders and compares, so a manifest row cannot be
    made to fit a line that was written some other way.
    """

    document: str = Field(min_length=1)
    text: str = Field(min_length=1)
    section: str = Field(min_length=1)
    entry_index: int = Field(ge=0)


class Omission(Strict):
    """An entry the store holds that this document leaves out.

    Recorded because an omission is as much a decision as an inclusion, and the
    candidate is owed the chance to say it was the wrong one.
    """

    section: str = Field(min_length=1)
    entry_index: int = Field(ge=0)
    text: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class Manifest(Strict):
    """`cv/generated/<offer_id>/v<N>/manifest.json`."""

    schema_version: Literal[1] = SCHEMA_VERSION
    offer_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    claims: tuple[Claim, ...] = ()
    omissions: tuple[Omission, ...] = ()
    # What the advert asked for that no store entry holds. Named here so the
    # candidate can decide — apply anyway and address it in the letter, or leave
    # this one — and never written into the document itself.
    gaps: tuple[str, ...] = ()
    # Fields the documents needed and the store does not hold, to ask the candidate.
    missing_fields: tuple[str, ...] = ()
    # T147: every stored voice preference this generation applied, so the
    # candidate can see what governed the document and retract a wrong one.
    voice_applied: tuple[VoiceApplied, ...] = ()
    # Stored corrections nothing could read: shown with every package, never dropped.
    voice_unreadable: tuple[VoiceUnreadable, ...] = ()
    # The sentence the candidate sees with the package, rendered once here so a
    # caller that never reads the skill's paragraph still carries it.
    voice_notice: str = ""


_BULLET_MARK = re.compile(r"^[-*•·‣]\s+")


def _one_line(text: str) -> str:
    """A multi-line value as one line: a claim is read back from disk line by line.

    Bullet marks are dropped and the lines joined, `;` separating those that end
    in no punctuation of their own. A single-line value is returned as it is.
    """
    lines = text.splitlines()
    if lines == [text] or not text:
        return text
    parts = [part for line in lines if (part := _BULLET_MARK.sub("", line.strip()))]
    joined = ""
    for part in parts:
        if joined:
            joined += " " if joined[-1] in ".,;:!?—-" else "; "
        joined += part
    return joined


def render_entry(section: str, entry: SourcedEntry) -> str:
    """The one line an entry becomes. The single source of a claim's wording.

    Both generation and measurement call this, which is what lets the check be
    an equality rather than a judgement about whether a sentence "matches" an
    entry.
    """
    return _one_line(_render(entry))


def _render(entry: SourcedEntry) -> str:
    if isinstance(entry, Experience):
        if entry.start and entry.end and entry.end.strip().lower() in OPEN_END_WORDS:
            # Only a stated marker: an empty end may just be an unknown date.
            span = f"{entry.start} \u2013 present"
        else:
            span = " to ".join(part for part in (entry.start, entry.end) if part)
        head = f"{entry.title}, {entry.organisation}"
        if span:
            head = f"{head} ({span})"
        return f"{head} — {_one_line(entry.description)}" if entry.description else head
    if isinstance(entry, Education):
        done = f" ({entry.completed})" if entry.completed else ""
        return f"{entry.qualification}, {entry.institution}{done}"
    if isinstance(entry, Skill):
        return f"{entry.name} ({entry.level})" if entry.level else entry.name
    if isinstance(entry, Certification):
        issued = f", {entry.issuer}" if entry.issuer else ""
        when = f" ({entry.obtained})" if entry.obtained else ""
        return f"{entry.name}{issued}{when}"
    if isinstance(entry, LanguageEntry):
        return f"{entry.language} ({entry.level})"
    if isinstance(entry, Episode):
        return entry.text
    if isinstance(entry, SourcedText):
        return entry.text
    raise GenerationError(f"no rendering is defined for a {type(entry).__name__} entry")


def _asked_name(entry: SourcedEntry, rendered: str) -> str:
    """What an advert has to mention for this entry to answer it: its name, not
    the level, issuer or year the CV line adds to it."""
    if isinstance(entry, (Skill, Certification)):
        return entry.name
    if isinstance(entry, LanguageEntry):
        return entry.language
    return rendered


def _entries(master: CVMaster, section: str) -> tuple[SourcedEntry, ...]:
    """A section's entries, with the scalar fields presented as sections of one.

    `headline` is a `SourcedText | None` rather than a tuple, but it is a claim
    like any other and must be addressable by `(section, index)` so a manifest
    row can name it.
    """
    value = getattr(master, section)
    if isinstance(value, tuple):
        return value
    return () if value is None else (value,)


def _mentions(haystack: str, needle: str) -> bool:
    """Is `needle` present in `haystack` as a whole term?

    Whole-term, never a bare substring: `"Java" in "JavaScript"` is true and
    means the opposite of what it would be used for here — it would let a store
    holding JavaScript answer an advert asking for Java, so the gap goes
    unnamed and the candidate is never told. That is the failure this module
    exists to prevent, arriving through the back door of a cheap test.

    Still an exact term match rather than a similarity score. Nothing here is
    entitled to decide that "Kubernetes" is close enough to "Docker".

    `++`, `#` and `&` continue a term (`C` is not held by `C++`, `C#` or
    `R&D`). A needle of one or two characters is also not found inside a
    hyphenated word, and one written with a capital is not found as the
    all-lowercase word (`Go` is not "go").
    """
    short = len(needle) <= 2
    before = r"(?<![\w&])" + (r"(?<!\w-)" if short else "")
    after = r"(?![\w#])(?!\+\+)(?!&\w)" + (r"(?!-(?!based\b)\w)" if short else "")
    found = re.finditer(f"{before}{re.escape(needle)}{after}", haystack, re.IGNORECASE)
    if short and needle != needle.lower():
        return any(not match.group(0).islower() for match in found)
    return next(found, None) is not None


def cites_withdrawn_turn(entry: SourcedEntry, withdrawn: frozenset[str]) -> bool:
    """Does `entry` cite a conversation turn a retraction currently suppresses?"""
    return any(
        isinstance(item, ConversationTurn) and item.evidence_id in withdrawn
        for item in entry.provenance
    )


def _holds(master: CVMaster, ask: str, withdrawn: frozenset[str] = frozenset()) -> bool:
    """Does any entry in the store hold what `ask` names?

    An entry that cites a withdrawn turn holds nothing (spec section 4.1,
    "suppressed everywhere derived"): a skill whose only provenance was
    retracted is a gap to name, not ground to mirror.
    """
    return any(
        _mentions(render_entry(section, entry), ask)
        for section in _CLAIMABLE
        for entry in _entries(master, section)
        if not cites_withdrawn_turn(entry, withdrawn)
    )


def _voice_filter(
    master: CVMaster,
    chosen: list[tuple[str, int]],
    preferences: tuple[VoicePreference, ...],
) -> tuple[list[tuple[str, int]], list[Omission]]:
    """Leave out every selected entry whose rendered line breaks a live preference.

    The rule is closed: it is applied to what each entry *renders to*, whatever
    section it is in and however it was chosen, so an entry added to a section
    later is covered without anyone remembering to list it. Nothing is
    rewritten (that would be inventing a claim); the entry is omitted and the
    omission names the preference, so the candidate can overrule it.
    """
    kept: list[tuple[str, int]] = []
    omitted: list[Omission] = []
    for section, index in chosen:
        text = render_entry(section, _entries(master, section)[index])
        broken = violations(text, preferences)
        if not broken:
            kept.append((section, index))
            continue
        omitted.append(
            Omission(
                section=section,
                entry_index=index,
                text=text,
                reason=(
                    "voice preference: matches once its invisible characters are read "
                    "as a space or as nothing: "
                    if contains_invisible(text)
                    else "voice preference: "
                )
                + "; ".join(p.statement for p in broken),
            )
        )
    return kept, omitted


def _trace_filter(
    store: ProfileStore, master: CVMaster, chosen: list[tuple[str, int]]
) -> tuple[list[tuple[str, int]], list[Omission]]:
    """T146: leave out every entry carrying a denial, or a number nothing the candidate said backs.

    Applied to every selected entry whatever its section, so a type added later is
    covered. Nothing is rewritten; the omission says why, so the candidate can say
    the absence themselves (and it is then recorded) or accept the gap.
    """
    kept: list[tuple[str, int]] = []
    omissions: list[Omission] = []
    for section, index in chosen:
        entry = _entries(master, section)[index]
        found = entry_defects(store, entry)
        if not found:
            kept.append((section, index))
            continue
        reasons = {
            "denial_outside_candidate_paragraph": (
                "a denial: a generated entry may not state an absence about the candidate, "
                "however much they said; only their own letter paragraph may"
            ),
            "hand_typed_count": (
                "a number no source holds: it is not in the words behind this entry, "
                "and a document has nothing to compute it from"
            ),
        }
        omissions.append(
            Omission(
                section=section,
                entry_index=index,
                text=render_entry(section, entry),
                reason="; ".join(dict.fromkeys(reasons[d.kind] for d in found)),
            )
        )
    return kept, omissions


_RETRACTED_REASON = "the candidate retracted the evidence this entry cites"


def _drop_retracted(
    master: CVMaster, picks: list[tuple[str, int]], withdrawn: frozenset[str]
) -> tuple[list[tuple[str, int]], list[Omission]]:
    """Leave out picks that cite a withdrawn turn, naming each in the omissions.

    `_select` does this for the entries it chooses; an approved story-bank episode
    is chosen by approval, not by `_select`, so without this it would be rendered
    and `prepare` would then refuse the whole draft.
    """
    kept: list[tuple[str, int]] = []
    omitted: list[Omission] = []
    for section, index in picks:
        entry = _entries(master, section)[index]
        if cites_withdrawn_turn(entry, withdrawn):
            omitted.append(
                Omission(
                    section=section,
                    entry_index=index,
                    text=render_entry(section, entry),
                    reason=_RETRACTED_REASON,
                )
            )
        else:
            kept.append((section, index))
    return kept, omitted


def _select(
    master: CVMaster,
    advert: str,
    asks: tuple[str, ...],
    withdrawn: frozenset[str] = frozenset(),
) -> tuple[list[tuple[str, int]], list[Omission]]:
    """Which entries this advert earns, and what that leaves out.

    An entry citing a withdrawn turn is never selected, whichever section it is
    in: `claim_is_backed` would refuse its line, so writing it only guaranteed
    that `prepare` refused the draft.
    """
    chosen: list[tuple[str, int]] = []
    omitted: list[Omission] = []

    def retracted(section: str, index: int, entry: SourcedEntry) -> bool:
        if not cites_withdrawn_turn(entry, withdrawn):
            return False
        omitted.append(
            Omission(
                section=section,
                entry_index=index,
                text=render_entry(section, entry),
                reason=_RETRACTED_REASON,
            )
        )
        return True

    for section in _ALWAYS:
        chosen.extend(
            (section, index)
            for index, entry in enumerate(_entries(master, section))
            if not retracted(section, index, entry)
        )

    for section in _SELECTED:
        for index, entry in enumerate(_entries(master, section)):
            if retracted(section, index, entry):
                continue
            rendered = render_entry(section, entry)
            # `_mentions` here too, not a substring test: selection and gap
            # naming have to agree about what "the store holds this" means, or
            # an ask can be answered by an entry that is simultaneously
            # reported as a gap — or, worse, not reported at all.
            if _mentions(advert, _asked_name(entry, rendered)) or any(
                _mentions(rendered, ask) for ask in asks
            ):
                chosen.append((section, index))
            else:
                omitted.append(
                    Omission(
                        section=section,
                        entry_index=index,
                        text=rendered,
                        reason="the advert does not ask for it",
                    )
                )
    return chosen, omitted


def _episode_picks(master: CVMaster, episodes: tuple[int, ...]) -> list[tuple[str, int]]:
    """Story-bank episodes cleared for *this* letter, by index.

    Never on the CV, and never selected by this module: an episode is something
    the candidate told the tool about themselves, and the only thing that can
    put one in front of an employer is a per-use approval recorded by
    `integral.approval`, which is the caller that passes an index here.

    Deduplicated, because one approval backs one line — a repeated index would
    otherwise print the episode twice off a single approval.
    """
    held = _entries(master, "episodes")
    for index in episodes:
        if not 0 <= index < len(held):
            raise GenerationError(f"no episode {index} in the store — there is nothing to include")
    return [("episodes", index) for index in dict.fromkeys(episodes)]


def _cv_lines(master: CVMaster, chosen: list[tuple[str, int]]) -> tuple[list[str], list[Claim]]:
    lines: list[str] = []
    claims: list[Claim] = []
    for section in _CLAIMABLE:
        picked = [index for name, index in chosen if name == section]
        if not picked:
            continue
        lines.append(f"## {_HEADINGS[section]}")
        for index in picked:
            text = render_entry(section, _entries(master, section)[index])
            lines.append(text)
            claims.append(Claim(document="cv.md", text=text, section=section, entry_index=index))
        lines.append("")
    return lines, claims


def _letter_lines(master: CVMaster, chosen: list[tuple[str, int]]) -> tuple[list[str], list[Claim]]:
    """Connective text plus the selected entries, and nothing else.

    Every sentence here is in `_SCAFFOLD`. The letter says what the candidate
    has; it does not characterise it, because a characterisation is a claim the
    store cannot back.
    """
    lines = [
        "Dear hiring team,",
        "",
        "Here is what I would bring to this role, and where it comes from:",
        "",
    ]
    claims: list[Claim] = []
    for section, index in chosen:
        text = render_entry(section, _entries(master, section)[index])
        lines.append(text)
        claims.append(Claim(document="letter.md", text=text, section=section, entry_index=index))
    lines.extend(["", "I would be glad to talk it through.", "", "Kind regards,"])
    return lines, claims


def _missing_fields(master: CVMaster, chosen: list[tuple[str, int]]) -> tuple[str, ...]:
    """The end dates the chosen jobs lack: unknown, or still held and not marked so."""
    return tuple(
        f"end date of {job.title}, {job.organisation}"
        for index, job in enumerate(master.experience)
        if ("experience", index) in chosen and not (job.end or "").strip()
    )


def next_version(store: ProfileStore, offer_id: str) -> int:
    """One past the highest `v<N>` already written for this offer."""
    root = store.path("cv", "generated", offer_id)
    if not root.is_dir():
        return 1
    found = [
        int(match.group(1))
        for child in root.iterdir()
        if child.is_dir() and (match := _VERSION_DIR.match(child.name))
    ]
    return max(found, default=0) + 1


class EmployerLinkError(ValueError):
    """The employer name is taken by another offer, or is not a plain name."""


def is_employer_alias(path: Path) -> bool:
    """True for `cv/generated/<employer-slug>`, a relative link naming one sibling
    offer directory and nothing else. A link that leaves the tree, chains through
    another link or carries a path separator is not an alias and stays refused
    wherever `cv/generated/` is walked."""
    if not path.is_symlink():
        return False
    target = path.readlink()
    if target.is_absolute() or len(target.parts) != 1 or target.name in ("", ".", ".."):
        return False
    sibling = path.parent / target
    return sibling.is_dir() and not sibling.is_symlink()


def link_employer(store: ProfileStore, offer_id: str, slug: str) -> Path:
    """Point `cv/generated/<slug>` at this offer's directory and return the link.

    Re-linking the same offer is a no-op; a slug already naming another offer is
    refused rather than re-pointed, because the path printed for that offer would
    then open this one's documents."""
    if not slug or "/" in slug or ":" in slug or slug in (".", "..") or slug == offer_id:
        raise EmployerLinkError(f"not a plain employer name: {slug!r}")
    link = store.path("cv", "generated") / slug
    # The directory is named by the file-safe form of the id (or the old one).
    if len(Path(offer_id).parts) != 1 or offer_id in (".", ".."):
        raise EmployerLinkError(f"{offer_id!r} is not an offer directory beside the link")
    dirname = file_safe(offer_id)
    if not (link.parent / dirname).exists() and (link.parent / offer_id).exists():
        dirname = offer_id  # a store written before ids were made file-safe
    target = link.parent / dirname
    if not target.is_dir() or target.is_symlink():
        raise EmployerLinkError(f"{offer_id!r} is not an offer directory beside the link")
    if link.is_symlink():
        if link.readlink() == Path(dirname):
            refresh_index(store)
            return link
        raise EmployerLinkError(f"{slug!r} already links to {link.readlink()}")
    if link.exists():
        raise EmployerLinkError(f"{slug!r} exists and is not a link")
    link.symlink_to(dirname, target_is_directory=True)
    refresh_index(store)
    return link


def generate(
    store: ProfileStore,
    master: CVMaster,
    *,
    offer_id: str,
    advert: str,
    asks: tuple[str, ...] = (),
    _approved_episodes: tuple[int, ...] = (),
) -> Manifest:
    """Write `cv/generated/<offer_id>/v<N>/` — CV, letter, and manifest.

    `_approved_episodes` names store episodes already approved for this one
    letter. It is underscored because `integral.approval` is its only supported
    caller: this module has no idea what an approval is and must not acquire
    one. A keyword argument inside a package cannot be made unforgeable, so the
    enforcement is not here — T46 re-reads the finished documents and refuses to
    make anything sendable that an approval on disk does not back.

    It is validated before anything is reserved or written, so a bad index costs
    no version number.
    """
    episode_picks = _episode_picks(master, _approved_episodes)
    preferences = stored_preferences(EvidenceLog(store))
    for line in sorted(_SCAFFOLD):
        if violations(line, preferences):
            # No entry to leave out: refusing is the only way not to emit it.
            raise GenerationError(
                f"the fixed line {line!r} breaks a stored voice preference — "
                "nothing was written; retract the preference or change the line"
            )
    withdrawn = withdrawn_turn_ids(store)
    chosen, omissions = _select(master, advert, asks, withdrawn)
    chosen, voice_omissions = _voice_filter(master, chosen, preferences)
    episode_picks, episode_retracted = _drop_retracted(master, episode_picks, withdrawn)
    episode_picks, episode_omissions = _voice_filter(master, episode_picks, preferences)
    chosen, trace_omissions = _trace_filter(store, master, chosen)
    episode_picks, episode_trace_omissions = _trace_filter(store, master, episode_picks)
    omissions = [
        *omissions,
        *episode_retracted,
        *voice_omissions,
        *episode_omissions,
        *trace_omissions,
        *episode_trace_omissions,
    ]
    # Only the headings this CV actually emits: a preference forbidding a word
    # that a section the CV does not have is titled must not refuse it.
    for section in _CLAIMABLE:
        heading = _HEADINGS[section]
        if any(name == section for name, _ in chosen) and violations(heading, preferences):
            raise GenerationError(
                f"the fixed line {heading!r} breaks a stored voice preference — "
                "nothing was written; retract the preference or change the line"
            )
    version = next_version(store, offer_id)

    # Reserve `v<N>` before rendering anything. `next_version` reads the
    # directory and two callers can read the same answer; an exclusive mkdir is
    # what makes the allocation a compare-and-swap rather than a hope, so the
    # loser is refused instead of quietly interleaving its files with the
    # winner's. "Never overwrites" has to hold against a second process too.
    where = ("cv", "generated", offer_id, f"v{version}")
    try:
        store.path(*where).mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise GenerationError(
            f"{offer_id} v{version} already exists — another generation took this "
            "version; nothing was written, and a fresh call will take the next one"
        ) from exc

    cv_lines, cv_claims = _cv_lines(master, chosen)
    letter_lines, letter_claims = _letter_lines(master, chosen + episode_picks)
    unreadable = unreadable_preferences(EvidenceLog(store))
    manifest = Manifest(
        offer_id=offer_id,
        version=version,
        claims=tuple(cv_claims + letter_claims),
        omissions=tuple(omissions),
        gaps=tuple(sorted({ask for ask in asks if not _holds(master, ask, withdrawn)})),
        missing_fields=_missing_fields(master, chosen),
        voice_applied=applied(preferences),
        voice_unreadable=unreadable,
        voice_notice=notice(applied(preferences), unreadable),
    )

    _atomic_write_text(store, "\n".join(cv_lines).rstrip("\n") + "\n", *where, "cv.md")
    _atomic_write_text(store, "\n".join(letter_lines).rstrip("\n") + "\n", *where, "letter.md")
    _atomic_write_json(store, manifest.model_dump(mode="json"), *where, "manifest.json")
    refresh_index(store)
    return manifest


def read_manifest(store: ProfileStore, offer_id: str, version: int) -> Manifest:
    path = store.path("cv", "generated", offer_id, f"v{version}", "manifest.json")
    return Manifest.model_validate_json(path.read_text(encoding="utf-8"))


def _exempt() -> frozenset[str]:
    """The closed set of lines that are not claims.

    `startswith("#")` was the wrong rule and is the reason this is a set: it
    exempted *any* heading, so a headline — candidate-written prose about the
    candidate — was invisible to the measurement, and anything typed after a
    `#` inherited that invisibility. Exemption is now membership in a fixed
    vocabulary, so a new exempt line costs a diff a reviewer sees.
    """
    return frozenset(_SCAFFOLD | {f"## {heading}" for heading in _HEADINGS.values()})


def _claim_lines(text: str) -> list[str]:
    """Every line of a document that asserts something about the candidate."""
    exempt = _exempt()
    return [line for raw in text.splitlines() if (line := raw.strip()) and line not in exempt]


def withdrawn_turn_ids(store: ProfileStore) -> frozenset[str]:
    """Evidence rows a retraction currently suppresses (chains of any depth)."""
    log = EvidenceLog(store)
    return log.suppressed_ids() if log.exists() else frozenset()


def claim_is_backed(master: CVMaster, claim: Claim, withdrawn: frozenset[str]) -> bool:
    """The ONE backing rule for a CV entry, shared by every gate that asks.

    The store must re-render to the claimed line, and **no** conversation turn
    the entry cites may be withdrawn: a value the candidate retracted is not
    something she stands behind, whichever section it sits in and wherever it
    falls among the entry's provenance items. `suppressed_ids` resolves a
    retraction of a retraction, so a restored turn backs its claim again.
    `integral.approval` calls this rather than keeping a copy, because a second
    copy of the rule is how the send path came to ignore retractions.
    """
    entries = _entries(master, claim.section)
    if claim.entry_index >= len(entries):
        return False
    entry = entries[claim.entry_index]
    if render_entry(claim.section, entry) != claim.text:
        return False
    return not cites_withdrawn_turn(entry, withdrawn)


def traceability(
    store: ProfileStore, master: CVMaster, offer_id: str, version: int
) -> dict[str, Any]:
    """The gate: the fraction of claim lines on disk that a store entry backs.

    Reads the **files**, not the objects that wrote them, and re-renders each
    manifest row's entry from the store. A row survives only if it names a real
    entry and that entry still renders to the line it claims.
    """
    where = store.path("cv", "generated", offer_id, f"v{version}")
    # A Counter, not a set: one manifest row backs **one** line. With a set, a
    # duplicated claim line kept passing — `claims_total` rose while membership
    # still succeeded — so an extra copy of a true sentence was a free line the
    # gate could not see. Each on-disk line consumes one row's worth of backing.
    backed: Counter[tuple[str, str]] = Counter()
    withdrawn = withdrawn_turn_ids(store)
    for claim in read_manifest(store, offer_id, version).claims:
        if claim_is_backed(master, claim, withdrawn):
            backed[(claim.document, claim.text)] += 1

    total = 0
    untraced: list[str] = []
    for document in sorted(where.glob("*.md")):
        for line in _claim_lines(document.read_text(encoding="utf-8")):
            total += 1
            key = (document.name, line)
            if backed[key] > 0:
                backed[key] -= 1
            else:
                untraced.append(f"{document.name}: {line}")

    # Backing nothing consumed: a manifest row describing a line the document
    # does not have. `cv_generation_traceability` cannot see this and should not
    # — every line still present still traces, so the fraction is honestly 1.0.
    # It is a different property: the manifest and the document have to agree
    # about what was sent. Step 12 reads these documents to prepare for the
    # interview, and a manifest claiming what the CV does not say would walk a
    # candidate into a question about a sentence nobody sent.
    unused = sorted(f"{document}: {text}" for (document, text), left in backed.items() if left > 0)

    return {
        # 1.0 over zero claims would be a document that says nothing passing the
        # gate that exists to keep documents honest. Null is the same third
        # outcome D-2 gives an unmeasurable score.
        "cv_generation_traceability": None if total == 0 else (total - len(untraced)) / total,
        "claims_total": total,
        "claims_untraced": sorted(untraced),
        "claims_unused": unused,
    }


# ---------------------------------------------------------------------------
# the gate — measured over the real corpus, against a stated fixture candidate

DEFAULT_FIXTURE_MASTER = _REPO_ROOT / "tests" / "fixtures" / "generation" / "master.json"

# What the measurement pretends each advert asks for. Two the fixture holds and
# two it does not, so every run exercises both branches: the mirrored word and
# the named gap. A measurement that only ever took the happy path would report
# 1.0 for a generator that had no gap handling at all.
_FIXTURE_ASKS: tuple[str, ...] = ("PostgreSQL", "Python", "Kubernetes", "Salesforce")


def _probe_entry(section: str, tag: str, turns: tuple[str, ...]) -> SourcedEntry:
    """One entry of `section` whose rendering carries `tag` and cites `turns` in order."""
    prov = tuple(ConversationTurn(evidence_id=turn) for turn in turns)
    if section == "headline":
        return SourcedText(text=f"Headline {tag}", provenance=prov)
    if section == "experience":
        return Experience(title=f"Role {tag}", organisation="Org", provenance=prov)
    if section == "education":
        return Education(qualification=f"Diploma {tag}", institution="Uni", provenance=prov)
    if section == "skills":
        return Skill(name=f"Skill {tag}", provenance=prov)
    if section == "certifications":
        return Certification(name=f"Cert {tag}", provenance=prov)
    if section == "languages":
        return LanguageEntry(language="en", level="professional", provenance=prov)
    raise GenerationError(f"the retraction probe has no builder for section {section!r}")


def _probe_master(tag: str, turns: tuple[str, ...]) -> CVMaster:
    fields: dict[str, Any] = {}
    for section in _CLAIMABLE:
        entry = _probe_entry(section, tag, turns)
        fields[section] = entry if section in SCALAR_FIELDS else (entry,)
    prov = tuple(ConversationTurn(evidence_id=turn) for turn in turns)
    fields["episodes"] = (Episode(kind="context", text=f"Story {tag}", provenance=prov),)
    return CVMaster(**fields)


def retracted_claims_still_traced() -> dict[str, int]:
    """`claims_tracing_to_a_retracted_row`: step 11 must not cite a withdrawn turn.

    The population is derived from `_CLAIMABLE` (every section a claim can come
    from, scalars included), so a section added later is probed, or the probe
    refuses to run. Each section gets one entry citing a live turn and then a
    **withdrawn** one (second, so a guard that reads only the first provenance
    item is caught), and a twin whose retraction was itself retracted, plus an
    approved story-bank episode on the same turns (the episodes branch). The
    retraction lands after drafting. Run through the real
    `generate`/`traceability`. The count is the sections whose
    withdrawn claim traceability still calls backed; the twin is the control
    that the check has not simply started refusing everything.
    """
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "profiles"
        identity = create_profile(root, "Retraction Probe", handle="probe", language="en")
        store = ProfileStore(root, identity.handle)
        log = EvidenceLog(store)

        def say(text: str, retracts: str | None = None) -> str:
            return log.append(
                recorded_at="2026-08-24T09:00:00Z",
                step="history" if retracts is None else "any",
                kind="statement" if retracts is None else "retraction",
                text=text,
                source="conversation",
                retracts=retracts,
            ).id

        rows = {name: say(f"said {name}") for name in ("live", "wrong", "restored")}

        traced_withdrawn = 0
        traced_live = 0
        for name, offer in (("wrong", "probe-wrong"), ("restored", "probe-restored")):
            master = _probe_master(name, (rows["live"], rows[name]))
            write_master(store, master)
            lines = {
                section: render_entry(section, _entries(master, section)[0])
                for section in _CLAIMABLE
            }
            # The episode rides in as an approved one: the episodes branch of the
            # guard is a different path from the CV sections' (T286, S1). It is
            # counted into the withdrawn metric only, so the live-claim control
            # and the section count stay what they were.
            manifest = generate(
                store,
                master,
                offer_id=offer,
                advert=" ".join(lines.values()),
                asks=(),
                _approved_episodes=(0,),
            )
            # Retract only after drafting: generation itself now leaves a withdrawn
            # entry out, so a probe that retracted first would stop reaching the
            # backing rule. This is the real order too -- a draft is written, then
            # the candidate takes a value back before it is sent.
            if name == "wrong":
                say("no", retracts=rows["wrong"])
            else:
                say("oops", retracts=say("no", retracts=rows["restored"]))
            measured = traceability(store, master, offer, manifest.version)
            untraced = {line.split(": ", 1)[1] for line in measured["claims_untraced"]}
            traced = sum(1 for line in lines.values() if line not in untraced)
            story = render_entry("episodes", master.episodes[0])
            story_traced = any(
                claim.section == "episodes" and claim.text == story for claim in manifest.claims
            ) and (story not in untraced)
            if name == "wrong":
                traced_withdrawn = traced + int(story_traced)
            else:
                traced_live = traced
    return {
        "claims_tracing_to_a_retracted_row": traced_withdrawn,
        "retraction_probe_sections": len(_CLAIMABLE),
        "retraction_probe_live_claims_traced": traced_live,
    }


def measure(
    fixture_master: Path = DEFAULT_FIXTURE_MASTER,
    store_path: Path | None = None,
) -> dict[str, Any]:
    """`cv_generation_traceability` over every advert in the labelled corpus.

    Real advert text, a stated fixture candidate. The candidate has to be a
    fixture — there is no person in this repository and there must not be — but
    the *adverts* are the committed corpus, so the denominator is real prose
    with real vocabulary rather than a sentence written to pass.
    """
    from integral.harness import DEFAULT_STORE_PATH, load_store

    master = CVMaster.model_validate_json(fixture_master.read_text(encoding="utf-8"))
    ads = load_store(store_path or DEFAULT_STORE_PATH)

    total = 0
    untraced: list[str] = []
    unused: list[str] = []
    gaps_named = 0
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "profiles"
        identity = create_profile(root, "Gate Fixture", handle="fixture", language="en")
        store = ProfileStore(root, identity.handle)
        write_master(store, master)
        for ad in ads:
            manifest = generate(store, master, offer_id=ad.id, advert=ad.text, asks=_FIXTURE_ASKS)
            gaps_named += len(manifest.gaps)
            measured = traceability(store, master, ad.id, manifest.version)
            total += measured["claims_total"]
            untraced.extend(f"{ad.id}/{line}" for line in measured["claims_untraced"])
            unused.extend(f"{ad.id}/{line}" for line in measured["claims_unused"])

    return {
        "cv_generation_traceability": None if total == 0 else (total - len(untraced)) / total,
        "claims_total": total,
        "claims_untraced": sorted(untraced),
        "claims_unused": sorted(unused),
        "adverts_generated": len(ads),
        "gaps_named": gaps_named,
        **retracted_claims_still_traced(),
    }


def write_evidence(
    evidence: Path = DEFAULT_EVIDENCE_PATH,
    fixture_master: Path = DEFAULT_FIXTURE_MASTER,
) -> dict[str, Any]:
    """Measure and record `status/evidence/T45.json`."""
    measured = measure(fixture_master)
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return measured


def _main(argv: list[str]) -> int:
    """Write T45's gate evidence. Exit 1 on any claim no store entry backs."""
    args = [arg for arg in argv[1:] if not arg.startswith("--")]
    measured = write_evidence(Path(args[0]) if args else DEFAULT_EVIDENCE_PATH)
    for line in measured["claims_untraced"]:
        print(f"✗ untraced claim: {line}", file=sys.stderr)
    for line in measured["claims_unused"]:
        print(f"✗ manifest row backs no line in the document: {line}", file=sys.stderr)
    print(json.dumps(measured, ensure_ascii=False))
    if measured["claims_unused"]:
        return 1
    if measured["claims_tracing_to_a_retracted_row"] != 0:
        print("a claim traces to a retracted row", file=sys.stderr)
        return 1
    if measured["retraction_probe_live_claims_traced"] != measured["retraction_probe_sections"]:
        print("the retraction probe's live claims no longer trace", file=sys.stderr)
        return 1
    # `== 1.0`, not "no untraced lines". A run that generated nothing at all
    # scores `None` with an empty untraced list, and exiting 0 on that would
    # report a gate met by a generator that produced no document.
    if measured["cv_generation_traceability"] != 1.0:
        print(
            f"cv_generation_traceability is {measured['cv_generation_traceability']!r}, not 1.0",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv))
