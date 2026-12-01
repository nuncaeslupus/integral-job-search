"""An advert republished across three or more months is flagged, never hidden."""

from __future__ import annotations

from pathlib import Path

import pytest

from integral import presentation
from integral.identity import ProfileStore, create_profile
from integral.offers import Offer, compute_offer_id
from integral.recurring_adverts import record_sighting, recurring_since


def _offer(company: str | None, title: str = "Backend Engineer", n: int = 0) -> Offer:
    text = f"{company} {title} {n}"
    return Offer(
        id=compute_offer_id(text),
        source="fixture",
        url=f"https://fixture.example/{n}",
        title=title,
        company=company,
        text=text,
    )


@pytest.fixture
def store(tmp_path: Path) -> ProfileStore:
    create_profile(tmp_path, "Fixture", handle="fixture", language="en", fiction=True)
    return ProfileStore(tmp_path, "fixture")


def test_three_distinct_months_is_flagged_with_the_first_month(store: ProfileStore) -> None:
    offer = _offer("Acme")
    for month in ("2026-03-04", "2026-05-09", "2026-08-01"):
        assert record_sighting(store, offer, f"{month}T00:00:00+00:00")
    assert recurring_since(store, offer) == "2026-03"


def test_two_months_is_not_flagged(store: ProfileStore) -> None:
    offer = _offer("Acme")
    for month in ("2026-03", "2026-04"):
        record_sighting(store, offer, month)
    assert recurring_since(store, offer) is None


def test_three_sightings_in_one_month_is_not_flagged(store: ProfileStore) -> None:
    offer = _offer("Acme")
    for day in ("01", "02", "03"):
        record_sighting(store, offer, f"2026-03-{day}T00:00:00+00:00")
    assert recurring_since(store, offer) is None


def test_the_title_is_normalised(store: ProfileStore) -> None:
    for month, title in (("2026-01", "Backend  Engineer"), ("2026-02", "backend engineer!")):
        record_sighting(store, _offer("ACME", title), month)
    record_sighting(store, _offer("Acme", "Backend Engineer"), "2026-03")
    assert recurring_since(store, _offer("acme", "BACKEND ENGINEER")) == "2026-01"


def test_two_employers_with_one_title_are_separate_pairs(store: ProfileStore) -> None:
    for month in ("2026-01", "2026-02", "2026-03"):
        record_sighting(store, _offer("Acme"), month)
    record_sighting(store, _offer("Globex"), "2026-03")
    assert recurring_since(store, _offer("Acme")) == "2026-01"
    assert recurring_since(store, _offer("Globex")) is None


def test_a_missing_employer_is_untracked_not_flagged(store: ProfileStore) -> None:
    offer = _offer("  ")
    assert not any(record_sighting(store, offer, m) for m in ("2026-01", "2026-02", "2026-03"))
    assert recurring_since(store, offer) is None


@pytest.mark.parametrize(
    ("language", "word"),
    [("en", "listed since"), ("es", "publicado desde"), ("ca", "publicat des de")],
)
def test_the_card_says_so_in_each_language(language: str, word: str) -> None:
    card = presentation.card(_offer("Acme"), language=language, recurring_since="2026-03")
    assert "2026-03" in card
    assert word in card.splitlines()[-1]


def test_a_card_without_the_flag_says_nothing() -> None:
    assert "2026-03" not in presentation.card(_offer("Acme"))


def test_an_unreadable_record_does_not_abort_and_is_kept(store: ProfileStore) -> None:
    path = store.path("recurring_adverts.json") if store.exists("recurring_adverts.json") else None
    assert path is None
    store.write_text("{not json", "recurring_adverts.json")
    offer = _offer("Acme")
    assert recurring_since(store, offer) is None
    with pytest.warns(UserWarning, match="unreadable"):
        assert record_sighting(store, offer, "2026-01")
    assert store.path("recurring_adverts.json.corrupt").read_text() == "{not json"
    assert recurring_since(store, offer) is None
