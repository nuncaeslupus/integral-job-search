"""`integral.applications prior`: an ATS re-lists a vacancy under a new id with a
trimmed title and refuses a second application within a year (Ashby, 2026-12-03).
Before preparing an application, the earlier one is named."""

from __future__ import annotations

from pathlib import Path

import pytest

from integral.applications import _cli
from integral.identity import ProfileStore, create_profile, file_safe
from integral.lifecycle import (
    record_application_status,
    save_lifecycle_offer,
    track_new_offer,
    transition,
)
from integral.offers import Offer, compute_offer_id
from integral.same_vacancy import possibly_same_vacancy

INTERNAL = "Fullstack Software Engineer (x/f/m) - Internal Holographic AI Platform"
RELISTED = "Fullstack Software Engineer - Holographic Platform"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "profiles"
    create_profile(r, "Fixture", handle="fixture", language="en", fiction=True)
    return r


def _save(root: Path, title: str, *, applied_at: str | None, company: str = "alan") -> str:
    store = ProfileStore(root, "fixture")
    offer = Offer(
        id=compute_offer_id(title + company),
        source="ashby",
        url=f"https://jobs.ashbyhq.com/alan/{abs(hash(title))}",
        title=title,
        company=company,
        text=title,
    )
    at = applied_at or "2026-11-20T00:00:00+00:00"
    record = track_new_offer(offer, at=at)
    if applied_at:
        for step in ("shortlisted", "applied"):
            offer, record = transition(offer, record, step, at=applied_at)
    save_lifecycle_offer(store, offer, record)
    return offer.id


def _prior(root: Path, *ids: str) -> int:
    return _cli(["prior", *ids, "--id", "fixture", "--input-dir", str(root)])


def test_relisted_vacancy_names_the_earlier_application(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    earlier = _save(root, INTERNAL, applied_at="2026-10-01T17:05:00+00:00")
    relisted = _save(root, RELISTED, applied_at=None)
    assert _prior(root, relisted) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"PRIOR {relisted}: posible duplicada: ya aplicado el 2026-10-01 a {INTERNAL} ({earlier})"
    ]


def test_other_team_other_employer_and_old_application_are_not_named(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _save(
        root,
        "Fullstack Software Engineer (x/f/m) - Mo Medical",
        applied_at="2026-11-01T00:00:00+00:00",
    )
    _save(root, INTERNAL, applied_at="2024-10-01T00:00:00+00:00", company="alan")  # > 365 days
    _save(root, INTERNAL, applied_at="2026-10-01T00:00:00+00:00", company="other")
    new = _save(root, "Fullstack Software Engineer (x/f/m) - Mo Companion", applied_at=None)
    relisted = _save(root, RELISTED, applied_at=None)
    assert _prior(root, new, relisted) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (INTERNAL, RELISTED, True),
        (
            "Fullstack Software Engineer - Mo Companion",
            "Fullstack Software Engineer - Mo Medical",
            False,
        ),
        (INTERNAL, "Fullstack Software Engineer - Automated Resolution", False),
        (
            "Senior Backend Engineer - Payments",
            "Backend Engineer - Payments",
            False,
        ),  # level differs
        ("Software Engineer", "Software Engineer - Payments", False),  # one word is not enough
    ],
)
def test_possibly_same_vacancy(a: str, b: str, expected: bool) -> None:
    assert possibly_same_vacancy("Alan", a, "alan", b) is expected


def test_on_disk_folder_form_of_an_id_is_accepted(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    earlier = _save(root, INTERNAL, applied_at="2026-10-01T17:05:00+00:00")
    relisted = _save(root, RELISTED, applied_at=None)
    assert _prior(root, file_safe(relisted)) == 1
    assert f"({earlier})" in capsys.readouterr().out


def test_status_record_alone_dates_a_rejected_application(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No `applied` transition in the lifecycle: the application record's
    `recorded_at` is the date named, which for `rejected` is the rejection date."""
    earlier = _save(root, INTERNAL, applied_at=None)
    record_application_status(
        ProfileStore(root, "fixture"), earlier, status="rejected", at="2026-10-05T09:00:00+00:00"
    )
    relisted = _save(root, RELISTED, applied_at=None)
    assert _prior(root, relisted) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"PRIOR {relisted}: posible duplicada: ya aplicado el 2026-10-05 a {INTERNAL} ({earlier})"
    ]


def test_one_corrupt_status_record_is_skipped_with_a_warning(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    earlier = _save(root, INTERNAL, applied_at="2026-10-01T17:05:00+00:00")
    broken = _save(root, "Data Engineer", applied_at=None)
    status = ProfileStore(root, "fixture").path("applications", broken, "status.json")
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text("{not json", encoding="utf-8")
    relisted = _save(root, RELISTED, applied_at=None)
    assert _prior(root, relisted) == 1
    captured = capsys.readouterr()
    assert f"({earlier})" in captured.out
    assert captured.err.startswith(f"WARN {broken}: skipped")


def test_the_earlier_title_is_printed_on_one_line(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _save(root, INTERNAL.replace(" - ", " -\n"), applied_at="2026-10-01T17:05:00+00:00")
    relisted = _save(root, RELISTED, applied_at=None)
    assert _prior(root, relisted) == 1
    assert len(capsys.readouterr().out.splitlines()) == 1
