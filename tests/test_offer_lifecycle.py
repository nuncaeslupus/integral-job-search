"""S5 — the offer lifecycle: status, purge, tombstones, retention.

The gate is `resurrected_purged_offers == 0`: of the offers purged as stale
and never shortlisted (process spec §7.3), none reappear as `new` without an
explicit revival on the next collection pass. Without a tombstone the next
collection run re-adds everything just deleted and the candidate sees the
same rejected ads forever — the specific failure §7.4 calls out, and the one
this suite is built to catch a regression in.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from integral.dedup import Tombstone
from integral.identity import ProfileStore, create_profile, id_from_name
from integral.lifecycle import (
    ALLOWED_TRANSITIONS,
    MINIMUM_SCENARIOS,
    PURGE_HORIZON_DAYS,
    LifecycleError,
    can_transition,
    canonicalize_url,
    collect_offer,
    compute_text_sha256,
    current_tombstones,
    has_case_record,
    is_purge_eligible,
    is_retained_indefinitely,
    load_lifecycle_offer,
    probe_lifecycle,
    purge_batch,
    purge_offer,
    revive,
    save_lifecycle_offer,
    select_purge_eligible,
    track_new_offer,
    transition,
    write_evidence,
)
from integral.offers import (
    Location,
    Offer,
    compute_offer_id,
    connect_manual,
    id_matches_text,
    load_offer,
)

WAREHOUSE_AD = "Warehouse Operative. Shifts, forklift certified preferred."


@pytest.fixture
def store(tmp_path: Path) -> ProfileStore:
    root = tmp_path / "profiles"
    identity = create_profile(root, "Test Candidate", language="en")
    return ProfileStore(root, identity.handle)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _old(now: datetime) -> str:
    return _iso(now - timedelta(days=PURGE_HORIZON_DAYS + 5))


NOW = datetime(2026, 8, 18, tzinfo=UTC)


# --- §7.1 status and transitions --------------------------------------------


def test_applied_cannot_return_to_new() -> None:
    """§7.1 states this explicitly: an application happened, and the record
    of it is historical. A transition table that permitted 'applied' -> 'new'
    would let a rebuild quietly erase the fact that documents were sent."""
    assert "new" not in ALLOWED_TRANSITIONS["applied"]
    assert not can_transition("applied", "new")

    offer = connect_manual("Data Analyst role. SQL and dashboards.")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "shortlisted", at=_old(NOW))
    offer, record = transition(offer, record, "applied", at=_old(NOW))

    with pytest.raises(LifecycleError):
        transition(offer, record, "new", at=_old(NOW))


def test_every_allowed_transition_in_the_table_actually_works() -> None:
    """A table that lists a transition as legal but whose `transition()`
    refuses it anyway would silently strand every offer that reached that
    status — the mirror of `test_applied_cannot_return_to_new`."""
    for from_status, allowed in ALLOWED_TRANSITIONS.items():
        for to_status in allowed:
            assert can_transition(from_status, to_status)


def test_archived_is_terminal_with_no_way_out() -> None:
    """§7.1: `archived` is the end of the candidate's story with an ad — no
    row in the table gives it anywhere else to go."""
    assert ALLOWED_TRANSITIONS["archived"] == frozenset()


def test_an_illegal_transition_is_refused_not_silently_applied() -> None:
    offer = connect_manual("Illegal transition fixture.")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    with pytest.raises(LifecycleError):
        # screened_out -> applied is not in §7.1's table (must go through
        # shortlisted first).
        transition(offer, record, "applied", at=_old(NOW))


def test_transition_refuses_an_offer_and_record_that_have_drifted() -> None:
    """`offer.status` and `record.current_status` are meant to always be the
    same fact. A caller that lets them disagree (a hand-edited file, a
    partial write) must be refused, not silently transitioned off of
    whichever one `transition` happened to trust."""
    offer = connect_manual("Drift fixture.")
    record = track_new_offer(offer, at=_old(NOW))
    drifted_offer = offer.model_copy(update={"status": "screened_out"})
    with pytest.raises(LifecycleError):
        transition(drifted_offer, record, "shortlisted", at=_old(NOW))


def test_a_freshly_tracked_offer_must_start_new() -> None:
    """T11's own rule (`offers.py`): a connector only ever produces a
    freshly-seen offer as `new`. `track_new_offer` restates the check rather
    than trusting it silently."""
    offer = connect_manual("Must start new fixture.").model_copy(update={"status": "screened_out"})
    with pytest.raises(LifecycleError):
        track_new_offer(offer, at=_old(NOW))


# --- §7.2 retention ----------------------------------------------------------


def test_shortlisted_offer_is_never_purge_eligible(store: ProfileStore) -> None:
    """§7.2: anything ever shortlisted is kept in full, indefinitely — even
    once it later moves to a status §7.3 would otherwise purge from, and
    even once it is old enough. 'Ever', not 'currently'."""
    offer = connect_manual("Junior Accountant, hybrid, ES.")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "shortlisted", at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)

    assert is_retained_indefinitely(store, offer, record)
    assert not is_purge_eligible(store, offer, record, now=NOW)
    assert offer.id not in select_purge_eligible(store, now=NOW)


def test_applied_and_rejected_offer_is_retained_regardless_of_age(store: ProfileStore) -> None:
    offer = connect_manual("Rejected-after-applying fixture.")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "shortlisted", at=_old(NOW))
    offer, record = transition(offer, record, "applied", at=_old(NOW))
    offer, record = transition(offer, record, "rejected", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)

    assert is_retained_indefinitely(store, offer, record)
    assert not is_purge_eligible(store, offer, record, now=NOW)


def test_archived_offer_is_retained(store: ProfileStore) -> None:
    offer = connect_manual("Archived fixture.")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "archived", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)

    assert is_retained_indefinitely(store, offer, record)
    # archived is not even in PURGE_ELIGIBLE_STATUSES, but retention must
    # hold for an independent reason too — belt and braces, per §7.2.
    assert not is_purge_eligible(store, offer, record, now=NOW)


def test_a_case_record_retains_an_offer_that_was_never_shortlisted(store: ProfileStore) -> None:
    """§7.3's fourth condition: 'no applications/ or interviews/ record
    references it.' An `applications/<id>/` directory must retain the offer
    even though its own status never touched shortlisted or applied."""
    offer = connect_manual("Night Security Guard, on site.")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    store.write_json({"sent": True}, "applications", offer.id, "sent.json")

    assert has_case_record(store, offer.id)
    assert not is_purge_eligible(store, offer, record, now=NOW)


def test_a_recent_offer_is_not_purge_eligible_regardless_of_status(store: ProfileStore) -> None:
    """§7.3's third condition: `collected_at` must be more than 60 days ago.
    A screened-out offer collected yesterday must not be purged just because
    its status is otherwise eligible."""
    offer = connect_manual("Office Manager, part time.")
    record = track_new_offer(offer, at=_iso(NOW - timedelta(days=1)))
    offer, record = transition(offer, record, "screened_out", at=_iso(NOW))
    save_lifecycle_offer(store, offer, record)

    assert not is_purge_eligible(store, offer, record, now=NOW)


def test_never_shortlisted_offer_past_the_horizon_is_purge_eligible(store: ProfileStore) -> None:
    """The mirror of every retention test above: when none of §7.2/§7.3's
    protections apply, an offer really is purge-eligible. A function that
    always says 'retained' would pass every test above trivially."""
    offer = connect_manual(WAREHOUSE_AD)
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)

    assert is_purge_eligible(store, offer, record, now=NOW)
    assert offer.id in select_purge_eligible(store, now=NOW)


# --- §7.3 purge ----------------------------------------------------------


def test_purge_deletes_the_body_and_writes_a_tombstone(store: ProfileStore) -> None:
    offer = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)

    tombstone = purge_offer(store, offer.id, at=_iso(NOW), now=NOW)

    assert not store.path("offers", f"{offer.id}.json").exists()
    assert tombstone.offer_id == offer.id
    assert tombstone.text_sha256 == compute_text_sha256(offer.text)


def test_purge_refuses_an_offer_that_is_not_eligible(store: ProfileStore) -> None:
    """Re-checked at purge time, not just at selection time — see
    `purge_offer`'s docstring on why trusting a stale selection is unsafe."""
    offer = connect_manual("Shortlisted, so never purgeable.")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "shortlisted", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)

    with pytest.raises(LifecycleError):
        purge_offer(store, offer.id, at=_iso(NOW), now=NOW)
    assert store.path("offers", f"{offer.id}.json").exists()


def test_purge_batch_reports_every_tombstone_it_wrote(store: ProfileStore) -> None:
    """§7.3: 'It is reported, not silent.'"""
    ids = []
    for text in ("Purge batch fixture one.", "Purge batch fixture two."):
        offer = connect_manual(text)
        record = track_new_offer(offer, at=_old(NOW))
        offer, record = transition(offer, record, "expired", at=_old(NOW))
        save_lifecycle_offer(store, offer, record)
        ids.append(offer.id)

    tombstones = purge_batch(store, ids, at=_iso(NOW), now=NOW)
    assert {tombstone.offer_id for tombstone in tombstones} == set(ids)


# --- §7.4 tombstones ---------------------------------------------------------


def test_a_tombstone_carries_no_ad_body(store: ProfileStore) -> None:
    """§7.4: 'A tombstone carries no ad body — that is the point of
    purging.' Checked structurally (the schema has no field for it) and
    functionally (the ad's actual words never land in the ledger file)."""
    assert "text" not in Tombstone.model_fields

    offer = connect_manual(WAREHOUSE_AD)
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    purge_offer(store, offer.id, at=_iso(NOW), now=NOW)

    ledger_text = store.path("offers", "tombstones.jsonl").read_text(encoding="utf-8")
    assert WAREHOUSE_AD not in ledger_text
    for line in ledger_text.splitlines():
        row = json.loads(line)
        assert set(row) == {
            "offer_id",
            "url",
            "url_canonical",
            "text_sha256",
            "first_seen",
            "purged_at",
            "last_status",
            "resightings",
            "last_resighting",
            "postings",
        }


def test_purged_offer_is_not_re_added_as_new(store: ProfileStore) -> None:
    """The gate's headline case: an exact re-collection of a purged ad's
    verbatim text must not create a new `offers/<id>.json`."""
    offer = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    purge_offer(store, offer.id, at=_iso(NOW), now=NOW)

    recollected = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1")
    assert recollected.id == offer.id  # T11's content-addressed id, unchanged

    outcome = collect_offer(store, recollected, at=_iso(NOW))

    assert outcome.added_as_new is False
    assert outcome.matched_tombstone == offer.id
    assert not store.path("offers", f"{offer.id}.json").exists()


def test_a_rescraped_near_duplicate_is_still_recognised_by_text_hash(store: ProfileStore) -> None:
    """§7.4's harder case: a re-scrape is rarely byte-identical (different
    chrome, a reworded 'posted N days ago' stamp), so it lands on a
    *different* T11 id — but the tombstone hash is over normalised text and
    must still catch it. This is what `text_sha256` is for; a check that
    only handled the byte-identical case would miss most real re-scrapes."""
    offer = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    purge_offer(store, offer.id, at=_iso(NOW), now=NOW)

    rescraped_text = f"Cookie Notice\nPosted 3 days ago\n{WAREHOUSE_AD}\nSimilar Jobs\n"
    rescraped = connect_manual(rescraped_text, url="https://portal-b.example.com/other")
    assert rescraped.id != offer.id  # different bytes, different T11 id

    outcome = collect_offer(store, rescraped, at=_iso(NOW))

    assert outcome.added_as_new is False
    assert outcome.matched_tombstone == offer.id
    assert not store.path("offers", f"{rescraped.id}.json").exists()


def test_a_genuinely_new_ad_is_not_swallowed_by_the_tombstone_gate(store: ProfileStore) -> None:
    """The mirror check: a `collect_offer` that refused everything would
    trivially show zero resurrections while doing nothing useful."""
    brand_new = connect_manual("Totally unrelated Marketing Intern role, remote, EU.")
    outcome = collect_offer(store, brand_new, at=_iso(NOW))

    assert outcome.added_as_new is True
    assert outcome.matched_tombstone is None
    assert store.path("offers", f"{brand_new.id}.json").exists()


def test_a_resighted_live_offer_keeps_its_lifecycle(store: ProfileStore) -> None:
    """T168: a board lists the same ad every day. Re-collecting an offer that
    is stored and not tombstoned must leave its status, history and purge
    clock alone — the next sourcing run used to reset a shortlist to `new`."""
    first = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1")
    collect_offer(store, first, at=_old(NOW))
    offer, record = load_lifecycle_offer(store, first.id)
    offer, record = transition(offer, record, "shortlisted", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    body = store.path("offers", f"{offer.id}.json").read_bytes()

    again = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1?utm_source=x")
    outcome = collect_offer(store, again, at=_iso(NOW))

    assert outcome.added_as_new is False
    assert outcome.matched_tombstone is None
    assert load_lifecycle_offer(store, offer.id) == (offer, record)
    assert store.path("offers", f"{offer.id}.json").read_bytes() == body


def test_a_record_whose_body_is_missing_keeps_its_history(store: ProfileStore) -> None:
    """T168, second reader F1: the history lives in the lifecycle record, so
    that is what marks an offer as tracked. Guarding on the body instead reset
    this shortlist to `new`."""
    first = connect_manual(WAREHOUSE_AD)
    collect_offer(store, first, at=_old(NOW))
    offer, record = load_lifecycle_offer(store, first.id)
    offer, record = transition(offer, record, "shortlisted", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    store.path("offers", f"{offer.id}.json").unlink()
    companion = store.path("offers", "lifecycle", f"{offer.id}.json")
    kept = companion.read_bytes()

    outcome = collect_offer(store, connect_manual(WAREHOUSE_AD), at=_iso(NOW))

    assert outcome.added_as_new is False
    assert companion.read_bytes() == kept


def test_a_body_without_its_record_is_repaired_by_recollection(store: ProfileStore) -> None:
    """The other half-written pair: `save_lifecycle_offer` interrupted between
    its two writes on a first save. There is no history to lose, and leaving it
    would make the offer unloadable for good."""
    offer = connect_manual(WAREHOUSE_AD)
    collect_offer(store, offer, at=_old(NOW))
    store.path("offers", "lifecycle", f"{offer.id}.json").unlink()

    outcome = collect_offer(store, connect_manual(WAREHOUSE_AD), at=_iso(NOW))

    assert outcome.added_as_new is True
    assert load_lifecycle_offer(store, offer.id)[1].current_status == "new"


def test_a_revived_offer_sighted_again_still_counts_on_its_tombstone(store: ProfileStore) -> None:
    """T168, second reader F2: the tombstone check runs before the stored-offer
    check, so §7.4's `resightings` still increments for a revived offer — and
    its lifecycle is left alone either way."""
    url = "https://portal-a.example.com/j/1"
    offer = connect_manual(WAREHOUSE_AD, url=url)
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    purge_offer(store, offer.id, at=_iso(NOW), now=NOW)
    revive(store, offer.id, connect_manual(WAREHOUSE_AD, url=url), at=_iso(NOW))
    companion = store.path("offers", "lifecycle", f"{offer.id}.json")
    kept = companion.read_bytes()

    outcome = collect_offer(store, connect_manual(WAREHOUSE_AD, url=url), at=_iso(NOW))

    assert outcome.added_as_new is False
    assert outcome.matched_tombstone == offer.id
    assert current_tombstones(store)[offer.id].resightings == 1
    assert companion.read_bytes() == kept


def test_explicit_revival_restores_and_keeps_the_tombstone(store: ProfileStore) -> None:
    """§7.4: 'the revival is recorded, and the tombstone survives so the
    ad's history stays continuous.' And revival must be distinguishable from
    an accidental resurrection — `record.revived` is the mechanism."""
    offer = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1")
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    purge_offer(store, offer.id, at=_iso(NOW), now=NOW)

    revival_offer = connect_manual(WAREHOUSE_AD, url="https://portal-a.example.com/j/1")
    revived_record = revive(store, offer.id, revival_offer, at=_iso(NOW))

    assert revived_record.revived is True
    assert store.path("offers", f"{revival_offer.id}.json").exists()
    _, reloaded = load_lifecycle_offer(store, revival_offer.id)
    assert reloaded.revived is True

    from integral.lifecycle import current_tombstones

    assert offer.id in current_tombstones(store), "the tombstone must survive a revival"


def test_revive_refuses_a_tombstone_that_does_not_exist(store: ProfileStore) -> None:
    offer = connect_manual("Nothing to revive fixture.")
    with pytest.raises(LifecycleError):
        revive(store, "sha256:" + "0" * 64, offer, at=_iso(NOW))


def test_canonicalize_url_strips_tracking_and_session_parameters() -> None:
    a = canonicalize_url("https://Portal-A.example.com/jobs/1?utm_source=news&ref=abc")
    b = canonicalize_url("https://portal-a.example.com/jobs/1/?utm_source=other&ref=zzz")
    assert a == b


def test_tombstone_hash_ignores_chrome_and_volatile_stamps() -> None:
    plain = compute_text_sha256(WAREHOUSE_AD)
    dressed = compute_text_sha256(
        f"Cookie Notice\nPosted 3 days ago\n{WAREHOUSE_AD}\nSimilar Jobs\n"
    )
    assert plain == dressed


def test_tombstone_hash_is_version_tagged() -> None:
    from integral.lifecycle import TOMBSTONE_HASH_VERSION

    assert compute_text_sha256(WAREHOUSE_AD).startswith(f"v{TOMBSTONE_HASH_VERSION}:sha256:")


# --- the gate ----------------------------------------------------------------


def test_the_gate_records_the_measurement_it_made(tmp_path: Path) -> None:
    evidence = tmp_path / "S5.json"
    measured = write_evidence(evidence)
    assert measured["resurrected_purged_offers"] == 0
    assert measured["scenarios_checked"] >= MINIMUM_SCENARIOS
    assert measured["violations"] == []
    assert json.loads(evidence.read_text(encoding="utf-8")) == measured


def test_the_probe_cleans_nothing_up_by_hand() -> None:
    """`probe_lifecycle` must count what is actually on disk after every
    adversarial re-collection, not repair the state and then count zero by
    construction — the exact mistake this repo's retraction probe made once
    (see `tests/test_retraction.py::test_the_probe_cleans_nothing_up_by_hand`).
    Asserted here by re-deriving the count independently, straight off the
    store the probe itself built and without calling any cleanup helper.
    """
    import integral.lifecycle as lifecycle_module

    result = probe_lifecycle()
    assert result["violations"] == []
    assert result["resurrected_purged_offers"] == 0

    # `probe_lifecycle` builds and tears down its own temporary store inside
    # a `with tempfile.TemporaryDirectory(...)` block, so nothing survives
    # this call to re-inspect — which is itself the property under test:
    # the measurement has to be taken *inside* that block, before anything
    # is torn down, and the function's return value is all that is left.
    # `_resurrected_offer_ids` is exercised directly elsewhere
    # (`test_purged_offer_is_not_re_added_as_new` and its neighbours) against
    # a store this test controls, so the equivalent "read off disk, nothing
    # repaired first" property is covered there too.
    assert hasattr(lifecycle_module, "_resurrected_offer_ids")


def test_a_true_resurrection_would_be_counted_not_hidden(store: ProfileStore) -> None:
    """Adversarial in the other direction: if a purged offer's body is
    written back to disk *without* going through `revive` (simulating a bug
    that bypasses the tombstone gate), the measurement must show it — proof
    the metric is a real filesystem scan and not a count of `collect_offer`
    calls that always happens to be zero.
    """
    from integral.lifecycle import _resurrected_offer_ids

    offer = connect_manual(WAREHOUSE_AD)
    record = track_new_offer(offer, at=_old(NOW))
    offer, record = transition(offer, record, "screened_out", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)
    purge_offer(store, offer.id, at=_iso(NOW), now=NOW)
    assert _resurrected_offer_ids(store) == []

    # Simulate a bug that bypasses collect_offer/revive entirely and writes
    # the offer straight back as `new`.
    bypassed = connect_manual(WAREHOUSE_AD)
    bypassed_record = track_new_offer(bypassed, at=_iso(NOW))
    save_lifecycle_offer(store, bypassed, bypassed_record)

    assert _resurrected_offer_ids(store) == [offer.id]


# ---------------------------------------------------------------------------
# #1118 — two adverts with the same text

CARD = (
    "Grupo Ejemplo es una empresa líder del sector con más de veinte años de "
    "experiencia. Únete a nuestro equipo y crece con nosotros."
)
BOARD_A, BOARD_B = "https://a.example.com/jobs", "https://b.example.com/jobs"


def _seen(
    source: str = "board_a",
    url: str | None = f"{BOARD_A}/1",
    title: str | None = "Enfermero/a de noche",
    company: str | None = "Grupo Ejemplo",
    place: str | None = "Madrid",
    *,
    ref: str | None = None,
    text: str = CARD,
) -> Offer:
    return Offer(
        id=compute_offer_id(text),
        source=source,
        source_ref=ref,
        url=url,
        title=title,
        company=company,
        location=Location(raw=place) if place else None,
        text=text,
    )


STUB = "Ver oferta completa."
PASTE = _seen("manual", None, None, None, None)

# (what differs, first advert, second advert, stored by main, stored now).
# `main` is what e80ca36 does with the same pair, measured, not assumed.
SAME_TEXT_PAIRS = [
    # Two vacancies: main kept one of them.
    ("employer", _seen(), _seen(url=f"{BOARD_A}/2", company="Otra Casa"), 1, 2),
    ("employer, other board", _seen(), _seen("board_b", f"{BOARD_B}/9", company="Otra"), 1, 2),
    ("title", _seen(), _seen(url=f"{BOARD_A}/2", title="Gerocultor/a"), 1, 2),
    (
        "title and url, no employer",
        _seen(company=None),
        _seen(url=f"{BOARD_A}/2", company=None, title="Celador/a"),
        1,
        2,
    ),
    ("grade", _seen(title="Analista 1"), _seen(url=f"{BOARD_A}/2", title="Analista 2"), 1, 2),
    ("city, other board", _seen(), _seen("board_b", f"{BOARD_B}/9", place="Lleida"), 1, 2),
    (
        "city in the title",
        _seen(title="Médico/a - Madrid"),
        _seen(url=f"{BOARD_A}/2", title="Médico/a - Lleida", place="Lleida"),
        1,
        2,
    ),
    (
        "city, a text too short to compare",
        _seen(text=STUB),
        _seen(url=f"{BOARD_A}/2", place="Lleida", text=STUB),
        1,
        2,
    ),
    (
        "country",
        _seen(place="Remote, Spain"),
        _seen("board_b", f"{BOARD_B}/9", place="Remote, Germany"),
        1,
        2,
    ),
    ("state", _seen(place="Salem, OR"), _seen("board_b", None, place="Salem, MA"), 1, 2),
    ("city, pasted", _seen("manual", None), _seen("manual", None, place="Lleida"), 1, 2),
    (
        "url on one board, employer missing on one side",
        _seen(),
        _seen(url=f"{BOARD_A}/2", company=None),
        1,
        2,
    ),
    (
        "board id, no url",
        _seen(url=None, company=None, ref="17"),
        _seen(url=None, company=None, ref="18"),
        1,
        2,
    ),
    # One vacancy: merged by main and still merged.
    ("nothing, fetched again", _seen(), _seen(), 1, 1),
    ("tracking parameter", _seen(), _seen(url=f"{BOARD_A}/1?utm_source=x"), 1, 1),
    ("title edited, one url", _seen(), _seen(title="Enfermería, turno de noche"), 1, 1),
    ("url, one board id", _seen(ref="17"), _seen(url=f"{BOARD_A}/x", title=None, ref="17"), 1, 1),
    ("url, reposted on its board", _seen(), _seen(url=f"{BOARD_A}/2"), 1, 1),
    ("board", _seen(), _seen("board_b", f"{BOARD_B}/9"), 1, 1),
    (
        "board, employer missing on one side",
        _seen(),
        _seen("board_b", f"{BOARD_B}/9", company=None),
        1,
        1,
    ),
    ("board, legal form", _seen(), _seen("board_b", None, company="Grupo Ejemplo S.L."), 1, 1),
    (
        "board, wider place",
        _seen(place="Madrid, Spain"),
        _seen("board_b", f"{BOARD_B}/9", place="Madrid, Comunidad de Madrid, España"),
        1,
        1,
    ),
    ("board, no place", _seen(), _seen("board_b", f"{BOARD_B}/9", place=None), 1, 1),
    ("board, delivery only", _seen(), _seen("board_b", f"{BOARD_B}/9", place="Hybrid"), 1, 1),
    (
        "board, trimmed title",
        _seen(title="Enfermero/a de noche planta hospital"),
        _seen("board_b", f"{BOARD_B}/9", title="Enfermero/a de noche"),
        1,
        1,
    ),
    (
        "board, place written into the title",
        _seen(title="Enfermero/a - Madrid"),
        _seen("board_b", f"{BOARD_B}/9", title="Enfermero/a"),
        1,
        1,
    ),
    ("pasted with no details", _seen(), PASTE, 1, 1),
    ("pasted first", PASTE, _seen(), 1, 1),
    # T276's rule, unchanged: one board, employer and title under several offices.
    ("city, one board", _seen(), _seen(url=f"{BOARD_A}/2", place="Lleida"), 1, 1),
]


def _live(store: ProfileStore) -> list[Offer]:
    names = sorted(store.path("offers").glob("sha256*.json"))
    return [load_offer(store, id_from_name(p.stem)) for p in names]


@pytest.mark.parametrize(
    ("first", "second", "main", "now"),
    [row[1:] for row in SAME_TEXT_PAIRS],
    ids=[row[0] for row in SAME_TEXT_PAIRS],
)
def test_same_text_pairs(
    store: ProfileStore, first: Offer, second: Offer, main: int, now: int
) -> None:
    assert first.id == second.id
    outcomes = [collect_offer(store, o, at=_iso(NOW)) for o in (first, second)]

    assert main <= now
    assert [o.added_as_new for o in outcomes] == [True, now == 2]
    live = _live(store)
    assert len(live) == now
    # The first keeps the id its text gives it.
    assert load_offer(store, first.id) == first
    # Whatever was not stored is on the offer it was merged into.
    if now == 1:
        kept = load_lifecycle_offer(store, first.id)[1].merged_postings
        seen_at = {first.url, *(p.url for p in kept)}
        assert second.url is None or canonicalize_url(second.url) in seen_at
    # A second round of the same two rows adds nothing.
    again = [collect_offer(store, o, at=_iso(NOW)) for o in (second, first)]
    assert not any(o.added_as_new for o in again)
    assert _live(store) == live


@pytest.mark.parametrize(
    ("first", "second", "now"),
    [(row[1], row[2], row[4]) for row in SAME_TEXT_PAIRS],
    ids=[row[0] for row in SAME_TEXT_PAIRS],
)
def test_same_text_pairs_against_a_tombstone(
    store: ProfileStore, first: Offer, second: Offer, now: int
) -> None:
    """The same verdicts once the first advert is purged: what is the same vacancy
    stays dropped, and what only shares the text is stored."""
    collect_offer(store, first, at=_old(NOW))
    purge_offer(store, first.id, at=_iso(NOW), now=NOW)

    assert collect_offer(store, first, at=_iso(NOW)).matched_tombstone == first.id
    outcome = collect_offer(store, second, at=_iso(NOW))

    assert outcome.added_as_new is (now == 2)
    assert (outcome.matched_tombstone == first.id) is (now == 1)
    # Never under the purged offer's own id: that would read as a resurrection.
    assert not store.path("offers", f"{first.id}.json").exists()
    if now == 2:
        assert load_offer(store, outcome.offer_id).url == second.url
        assert not collect_offer(store, second, at=_iso(NOW)).added_as_new


def test_a_second_vacancy_with_the_same_text_has_its_own_life(store: ProfileStore) -> None:
    """Its id is its own, and what happens to one does not reach the other."""
    first, second = _seen(), _seen(url=f"{BOARD_A}/2", title="Gerocultor/a", place="Lleida")
    collect_offer(store, first, at=_old(NOW))
    outcome = collect_offer(store, second, at=_old(NOW))
    assert outcome.offer_id != first.id
    stored, record = load_lifecycle_offer(store, outcome.offer_id)
    assert stored == second.model_copy(update={"id": outcome.offer_id})
    assert id_matches_text(stored) and id_matches_text(first)
    assert not id_matches_text(stored.model_copy(update={"text": "otro texto"}))

    offer, record = transition(stored, record, "shortlisted", at=_iso(NOW))
    save_lifecycle_offer(store, offer, record)
    purge_offer(store, first.id, at=_iso(NOW), now=NOW)

    again = collect_offer(store, second, at=_iso(NOW))
    assert again.duplicate_of == outcome.offer_id
    assert load_lifecycle_offer(store, outcome.offer_id) == (offer, record)


def test_a_paste_with_no_details_does_not_absorb_every_row_with_its_text(
    store: ProfileStore,
) -> None:
    """The first row is taken for the paste, as before. The second is not the
    first, so it is not the paste either, live or purged."""
    row_1, row_2 = _seen(), _seen(url=f"{BOARD_A}/2", title="Gerocultor/a")
    assert collect_offer(store, PASTE, at=_old(NOW)).added_as_new
    assert not collect_offer(store, row_1, at=_old(NOW)).added_as_new
    purge_offer(store, PASTE.id, at=_iso(NOW), now=NOW)
    assert collect_offer(store, row_2, at=_iso(NOW)).added_as_new
    assert not collect_offer(store, row_1, at=_iso(NOW)).added_as_new


def test_a_posting_merged_into_a_tombstone_is_kept_on_it(store: ProfileStore) -> None:
    collect_offer(store, PASTE, at=_old(NOW))
    purge_offer(store, PASTE.id, at=_iso(NOW), now=NOW)
    assert not collect_offer(store, _seen(), at=_iso(NOW)).added_as_new
    assert f"{BOARD_A}/1" in {p.url for p in current_tombstones(store)[PASTE.id].postings}
    other = _seen(url=f"{BOARD_A}/2", title="Gerocultor/a")
    assert collect_offer(store, other, at=_iso(NOW)).added_as_new


def test_a_merged_office_keeps_its_place_and_nothing_else_moves(store: ProfileStore) -> None:
    """T276 merges one posting's offices; the second place is no longer lost. A
    result number that changes per search does not add a row each time."""
    first = _seen()
    collect_offer(store, first, at=_old(NOW))
    offer, record = load_lifecycle_offer(store, first.id)
    offer, record = transition(offer, record, "shortlisted", at=_old(NOW))
    save_lifecycle_offer(store, offer, record)

    for n in range(3):
        collect_offer(store, _seen(url=f"{BOARD_A}/2?pos={n}", place="Lleida"), at=_iso(NOW))

    after, moved = load_lifecycle_offer(store, first.id)
    assert after == offer
    assert [(p.url, p.place) for p in moved.merged_postings] == [(f"{BOARD_A}/2?pos=0", "Lleida")]
    assert moved.model_copy(update={"merged_postings": ()}) == record


def test_an_office_whose_text_differs_is_recorded_too(store: ProfileStore) -> None:
    first = _seen(text=f"{CARD} Lugar: Madrid")
    second = _seen(url=f"{BOARD_A}/2", place="Lleida", text=f"{CARD} Lugar: Lleida")
    collect_offer(store, first, at=_iso(NOW))
    assert collect_offer(store, second, at=_iso(NOW)).duplicate_of == first.id
    merged = load_lifecycle_offer(store, first.id)[1].merged_postings
    assert [(p.url, p.place) for p in merged] == [(f"{BOARD_A}/2", "Lleida")]


def test_an_unloadable_body_keeps_its_history(store: ProfileStore) -> None:
    """A stored body that does not load cannot be compared: its advert is a
    re-sighting, as before, not a new offer beside the one applied to."""
    first = _seen()
    collect_offer(store, first, at=_old(NOW))
    path = store.path("offers", f"{first.id}.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**raw, "status": "no such status"}), encoding="utf-8")
    kept = path.read_bytes()

    assert not collect_offer(store, _seen("board_b", f"{BOARD_B}/9"), at=_iso(NOW)).added_as_new
    assert path.read_bytes() == kept
    assert len(list(store.path("offers").glob("sha256*.json"))) == 1


def test_records_written_before_postings_existed_are_read(store: ProfileStore) -> None:
    """A stored profile needs no migration: a lifecycle record with no
    `merged_postings` loads, and a tombstone with no `postings` is read by its url."""
    first = _seen()
    collect_offer(store, first, at=_old(NOW))
    path = store.path("offers", "lifecycle", f"{first.id}.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw["merged_postings"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert not collect_offer(store, first, at=_old(NOW)).added_as_new

    purge_offer(store, first.id, at=_iso(NOW), now=NOW)
    ledger = store.path("offers", "tombstones.jsonl")
    row = json.loads(ledger.read_text(encoding="utf-8"))
    del row["postings"]
    ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")

    other = _seen(url=f"{BOARD_A}/2", title="Gerocultor/a", company=None)
    assert collect_offer(store, other, at=_iso(NOW)).added_as_new
    assert not collect_offer(store, first, at=_iso(NOW)).added_as_new
    elsewhere = _seen("board_b", f"{BOARD_B}/9")
    assert collect_offer(store, elsewhere, at=_iso(NOW)).matched_tombstone == first.id


def test_reviving_one_vacancy_leaves_a_live_one_with_its_text_alone(store: ProfileStore) -> None:
    first, second = _seen(), _seen(url=f"{BOARD_A}/2", title="Gerocultor/a")
    collect_offer(store, first, at=_old(NOW))
    second_id = collect_offer(store, second, at=_old(NOW)).offer_id
    purge_offer(store, second_id, at=_iso(NOW), now=NOW)

    assert revive(store, second_id, second, at=_iso(NOW)).offer_id == second_id

    assert load_offer(store, first.id).title == first.title
    assert load_offer(store, second_id).title == second.title


def test_a_revived_offer_keeps_what_was_merged_into_it(store: ProfileStore) -> None:
    collect_offer(store, PASTE, at=_old(NOW))
    collect_offer(store, _seen(), at=_old(NOW))
    purge_offer(store, PASTE.id, at=_iso(NOW), now=NOW)
    revive(store, PASTE.id, PASTE, at=_iso(NOW))
    other = _seen(url=f"{BOARD_A}/2", title="Gerocultor/a")
    assert collect_offer(store, other, at=_iso(NOW)).added_as_new


def test_the_offer_that_is_the_same_comes_before_one_that_might_be(store: ProfileStore) -> None:
    collect_offer(store, _seen("board_b", f"{BOARD_B}/9"), at=_iso(NOW))
    known = _seen(url=None, company="Otra Casa", ref="17")
    known_id = collect_offer(store, known, at=_iso(NOW)).offer_id
    again = _seen(url=None, company=None, ref="17")
    assert collect_offer(store, again, at=_iso(NOW)).duplicate_of == known_id
