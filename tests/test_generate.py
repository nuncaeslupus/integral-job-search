"""T45 — per-advert generation: every claim traces to a store entry.

The gate this suite carries is the one the spec calls the single worst thing
this project could ship if it fails. So the tests are built so that the metric
can be *wrong*: `test_the_traceability_check_would_notice_an_invented_claim`
plants a line no store entry backs and requires the fraction to drop. A gate
that cannot fail is not a gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from integral.cv_store import (
    Certification,
    CVMaster,
    Experience,
    Skill,
    SourcedText,
    write_master,
)
from integral.generate import (
    EmployerLinkError,
    GenerationError,
    _mentions,
    generate,
    is_employer_alias,
    link_employer,
    read_manifest,
    render_entry,
    traceability,
)
from integral.identity import ProfileStore, create_profile


@pytest.fixture
def store(tmp_path: Path) -> ProfileStore:
    root = tmp_path / "profiles"
    identity = create_profile(root, "Ada Lovelace", handle="ada", language="en")
    return ProfileStore(root, identity.handle)


@pytest.fixture
def master(store: ProfileStore) -> CVMaster:
    built = CVMaster(
        experience=(
            Experience(
                title="Data migration lead",
                organisation="Cintra Logistics",
                start="2021",
                end="2025",
                description="Moved the billing system off the mainframe.",
            ),
        ),
        skills=(Skill(name="PostgreSQL", level="strong"), Skill(name="Catalan payroll law")),
    )
    write_master(store, built)
    return built


ADVERT = (
    "We are hiring a data engineer in Girona. You will own a PostgreSQL estate "
    "and lead a migration off legacy systems. Kubernetes experience required."
)


def test_every_claim_traces_to_a_store_entry(store: ProfileStore, master: CVMaster) -> None:
    """The gate itself: measured over the manifest, against the store."""
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL", "Kubernetes"))
    measured = traceability(store, master, "girona-1", version=1)
    assert measured["cv_generation_traceability"] == 1.0
    assert measured["claims_total"] > 0
    assert measured["claims_untraced"] == []


def test_the_traceability_check_would_notice_an_invented_claim(
    store: ProfileStore, master: CVMaster
) -> None:
    """The metric must be able to fail, or it is decoration.

    A line is appended to the finished CV that no manifest row backs — exactly
    what a model that free-wrote one extra sentence would produce.
    """
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    cv = store.path("cv", "generated", "girona-1", "v1", "cv.md")
    cv.write_text(cv.read_text() + "Ten years of Kubernetes in production.\n", encoding="utf-8")

    measured = traceability(store, master, "girona-1", version=1)
    assert measured["cv_generation_traceability"] < 1.0
    assert measured["claims_untraced"] == ["cv.md: Ten years of Kubernetes in production."]


def test_regeneration_writes_a_new_version(store: ProfileStore, master: CVMaster) -> None:
    """`v1` survives byte-identical after `v2` is written."""
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    v1 = store.path("cv", "generated", "girona-1", "v1")
    before = {p.name: p.read_bytes() for p in sorted(v1.iterdir())}

    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL", "migration"))
    assert store.path("cv", "generated", "girona-1", "v2").is_dir()
    after = {p.name: p.read_bytes() for p in sorted(v1.iterdir())}
    assert after == before, "an earlier version may already be with an employer"


def test_versions_are_not_capped(store: ProfileStore, master: CVMaster) -> None:
    """As many rounds as the candidate needs (owner, 2026-10-16): a fourth is written."""
    for _ in range(4):
        generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    assert store.path("cv", "generated", "girona-1", "v4").is_dir()
    # A cap of any size is refused, not only three: past a million rounds is still allowed.
    store.path("cv", "generated", "girona-1", "v1000000").mkdir()
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    assert store.path("cv", "generated", "girona-1", "v1000001").is_dir()


def test_advert_wording_is_mirrored_only_over_held_ground(
    store: ProfileStore, master: CVMaster
) -> None:
    """A required skill the store does not hold never appears in the draft."""
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL", "Kubernetes"))
    written = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted(store.path("cv", "generated", "girona-1", "v1").iterdir())
        if p.suffix == ".md"
    )
    assert "PostgreSQL" in written, "held ground is mirrored in the advert's own word"
    assert "Kubernetes" not in written, "borrowing a phrase you cannot hold is a lie"

    manifest = read_manifest(store, "girona-1", version=1)
    assert "Kubernetes" in manifest.gaps, "the gap is named, not hidden"


def test_an_unheld_ask_is_never_smuggled_into_the_manifest(
    store: ProfileStore, master: CVMaster
) -> None:
    """The gap list is a report to the candidate, not a claim in the document."""
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("Kubernetes",))
    manifest = read_manifest(store, "girona-1", version=1)
    assert all("Kubernetes" not in claim.text for claim in manifest.claims)


def test_a_duplicated_claim_line_is_not_free(store: ProfileStore, master: CVMaster) -> None:
    """One manifest row backs one line — CodeRabbit on #126.

    A set-membership check passed a second copy of a true sentence: the total
    rose and membership still succeeded, so an extra line was invisible. An
    extra line is exactly what an over-eager draft produces.
    """
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    cv = store.path("cv", "generated", "girona-1", "v1", "cv.md")
    duplicated = next(
        line for line in cv.read_text(encoding="utf-8").splitlines() if "Cintra" in line
    )
    cv.write_text(cv.read_text(encoding="utf-8") + duplicated + "\n", encoding="utf-8")

    measured = traceability(store, master, "girona-1", version=1)
    assert measured["cv_generation_traceability"] < 1.0
    assert measured["claims_untraced"] == [f"cv.md: {duplicated}"]


def test_a_headline_is_a_claim_and_not_a_heading(store: ProfileStore) -> None:
    """Candidate-written prose is a claim whatever it is typeset as.

    Excluding every `#` line exempted the headline from measurement, so anything
    typed after a `#` inherited that invisibility.
    """
    built = CVMaster(
        headline=SourcedText(text="Backend engineer — data platforms"),
        skills=(Skill(name="PostgreSQL", level="strong"),),
    )
    write_master(store, built)
    generate(store, built, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    assert traceability(store, built, "girona-1", version=1)["cv_generation_traceability"] == 1.0

    cv = store.path("cv", "generated", "girona-1", "v1", "cv.md")
    cv.write_text(
        cv.read_text(encoding="utf-8") + "# Ten years of Kubernetes in production.\n",
        encoding="utf-8",
    )
    measured = traceability(store, built, "girona-1", version=1)
    assert measured["claims_untraced"] == ["cv.md: # Ten years of Kubernetes in production."]


def test_an_ask_is_held_only_as_a_whole_term(store: ProfileStore) -> None:
    """`"Java" in "JavaScript"` is true and means the opposite of what it is for.

    A substring test let a store holding JavaScript answer an advert asking for
    Java, so the gap went unnamed and the candidate was never told.
    """
    built = CVMaster(skills=(Skill(name="JavaScript", level="strong"),))
    write_master(store, built)
    generate(store, built, offer_id="girona-1", advert="We need Java.", asks=("Java",))

    manifest = read_manifest(store, "girona-1", version=1)
    assert "Java" in manifest.gaps, "a gap the store cannot hold must be named"
    assert all("JavaScript" not in claim.text for claim in manifest.claims)


def test_a_version_directory_is_reserved_before_anything_is_written(
    store: ProfileStore, master: CVMaster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Allocation is a compare-and-swap, so a second writer is refused, not merged."""
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    first = store.path("cv", "generated", "girona-1", "v1", "cv.md").read_bytes()

    # The real race: a second caller that read the directory before the first
    # wrote, so it still believes v1 is free. Pinning `next_version` is how that
    # window is reproduced without two processes.
    monkeypatch.setattr("integral.generate.next_version", lambda store, offer_id: 1)
    with pytest.raises(GenerationError, match="already exists"):
        generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("Python",))
    assert store.path("cv", "generated", "girona-1", "v1", "cv.md").read_bytes() == first


def test_a_document_with_no_claims_does_not_score_one(store: ProfileStore) -> None:
    """An empty store generates nothing, and nothing is not a gate that passed."""
    built = CVMaster()
    write_master(store, built)
    generate(store, built, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    measured = traceability(store, built, "girona-1", version=1)
    assert measured["claims_total"] == 0
    assert measured["cv_generation_traceability"] is None, "null, never a passing 1.0"


def test_a_deleted_claim_line_is_caught_even_though_the_fraction_stays_one(
    store: ProfileStore, master: CVMaster
) -> None:
    """The manifest and the document have to agree about what was sent.

    Deleting a line leaves every remaining line traced, so
    `cv_generation_traceability` is honestly 1.0 — this is a different property,
    and it needs its own number. Step 12 reads these documents to prepare for
    the interview; a manifest claiming what the CV does not say would walk a
    candidate into a question about a sentence nobody sent.
    """
    generate(store, master, offer_id="girona-1", advert=ADVERT, asks=("PostgreSQL",))
    cv = store.path("cv", "generated", "girona-1", "v1", "cv.md")
    kept = [line for line in cv.read_text(encoding="utf-8").splitlines() if "Cintra" not in line]
    dropped = next(line for line in cv.read_text(encoding="utf-8").splitlines() if "Cintra" in line)
    cv.write_text("\n".join(kept) + "\n", encoding="utf-8")

    measured = traceability(store, master, "girona-1", version=1)
    assert measured["cv_generation_traceability"] == 1.0, "every surviving line still traces"
    assert measured["claims_unused"] == [f"cv.md: {dropped}"]


def test_the_employer_link_is_relative_idempotent_and_never_repointed(store: ProfileStore) -> None:
    root = store.path("cv", "generated")
    (root / "offer-a" / "v1").mkdir(parents=True)
    (root / "offer-b" / "v1").mkdir(parents=True)
    link = link_employer(store, "offer-a", "acme")
    assert link.readlink() == Path("offer-a") and (link / "v1").is_dir()
    assert is_employer_alias(link)
    assert link_employer(store, "offer-a", "acme") == link
    with pytest.raises(EmployerLinkError):
        link_employer(store, "offer-b", "acme")
    assert link.readlink() == Path("offer-a")
    for bad in ("", "..", "x/y", "offer-b"):
        with pytest.raises(EmployerLinkError):
            link_employer(store, "offer-b", bad)
    for bad in ("sha256:abc", "a:b"):
        with pytest.raises(EmployerLinkError):
            link_employer(store, "offer-b", bad)
    for target in ("acme", "offer-z", "../x", "offer-a/v1"):
        with pytest.raises(EmployerLinkError):
            link_employer(store, target, "foo")
    assert not (root / "foo").is_symlink()


def test_a_link_out_of_the_tree_or_through_a_link_is_not_an_alias(
    store: ProfileStore, tmp_path: Path
) -> None:
    root = store.path("cv", "generated")
    (root / "offer-a").mkdir(parents=True)
    (root / "out").symlink_to(tmp_path, target_is_directory=True)
    (root / "up").symlink_to("../generated/offer-a", target_is_directory=True)
    (root / "chain").symlink_to("up", target_is_directory=True)
    (root / "gone").symlink_to("offer-z", target_is_directory=True)
    assert not any(is_employer_alias(root / n) for n in ("out", "up", "chain", "gone", "offer-a"))


@pytest.mark.parametrize(
    ("haystack", "needle"),
    [
        ("C++ (advanced)", "C"),
        ("C# (strong)", "C"),
        ("R&D lead", "R"),
        ("my go-to tool", "Go"),
        ("happy to go further", "Go"),
        ("Objective-C", "C"),
        ("AT&T", "T"),
    ],
)
def test_a_term_is_not_held_by_a_longer_one(haystack: str, needle: str) -> None:
    assert not _mentions(haystack, needle)


@pytest.mark.parametrize(
    ("haystack", "needle"),
    [
        ("C, C++ and more", "C"),
        ("C/C++", "C"),
        ("We write Go.", "Go"),
        ("Go (expert)", "go"),
        ("Python-based services", "Python"),
        ("We need Python.", "Python"),
        ("C++ and C#", "C++"),
        ("Java+Spring", "Java"),
        ("#Python", "Python"),
        ("statistics in R.", "R"),
    ],
)
def test_a_term_is_still_found(haystack: str, needle: str) -> None:
    assert _mentions(haystack, needle)


def test_a_skill_with_a_level_is_selected_from_the_advert(store: ProfileStore) -> None:
    built = CVMaster(
        skills=(Skill(name="Python", level="expert"), Skill(name="Cobol", level="basic")),
        certifications=(Certification(name="CKA", issuer="CNCF", obtained="2023"),),
    )
    write_master(store, built)
    generate(store, built, offer_id="o1", advert="We need a Python engineer with CKA.")

    claims = {claim.text for claim in read_manifest(store, "o1", version=1).claims}
    assert {"Python (expert)", "CKA, CNCF (2023)"} <= claims
    assert "Cobol (basic)" not in claims


def test_a_multi_line_description_is_still_traceable(store: ProfileStore) -> None:
    built = CVMaster(
        experience=(
            Experience(
                title="Lead",
                organisation="Acme",
                description="- Mentored interns\n- Built the pipeline.\n\nRan releases",
            ),
        )
    )
    write_master(store, built)
    generate(store, built, offer_id="o1", advert="Lead wanted.")

    measured = traceability(store, built, "o1", 1)
    assert measured["cv_generation_traceability"] == 1.0
    cv = (store.path("cv", "generated", "o1", "v1") / "cv.md").read_text(encoding="utf-8")
    assert "Lead, Acme — Mentored interns; Built the pipeline. Ran releases" in cv


@pytest.mark.parametrize("description", ["Mentored interns.\n", "Mentored interns.\r\n"])
def test_a_trailing_line_break_is_still_traceable(store: ProfileStore, description: str) -> None:
    role = Experience(title="Lead", organisation="Acme", description=description)
    built = CVMaster(experience=(role,))
    write_master(store, built)
    generate(store, built, offer_id="o1", advert="Lead wanted.")

    assert traceability(store, built, "o1", 1)["cv_generation_traceability"] == 1.0


def test_a_based_compound_names_a_short_term() -> None:
    assert _mentions("Go-based services", "Go")


@pytest.mark.parametrize(
    ("start", "end", "span"),
    [
        ("2020", None, "(2020)"),
        ("2020", "present", "(2020 \u2013 present)"),
        ("2020", "Actualidad", "(2020 \u2013 present)"),
        ("2019", "2021", "(2019 to 2021)"),
        (None, "2021", "(2021)"),
    ],
)
def test_a_current_job_is_printed_as_running_to_the_present(
    start: str | None, end: str | None, span: str
) -> None:
    job = Experience(title="Staff engineer", organisation="New Co", start=start, end=end)
    assert render_entry("experience", job) == f"Staff engineer, New Co {span}"


def test_a_job_with_no_end_date_is_reported_as_missing(tmp_path: Path) -> None:
    identity = create_profile(tmp_path, "Ada Lovelace", handle="ada", language="en")
    store = ProfileStore(tmp_path, identity.handle)
    built = CVMaster(
        experience=(
            Experience(title="Analyst", organisation="Old Co", start="2009"),
            Experience(title="Lead", organisation="New Co", start="2020", end="present"),
        )
    )

    manifest = generate(store, built, offer_id="o1", advert="Lead wanted.")

    assert manifest.missing_fields == ("end date of Analyst, Old Co",)
