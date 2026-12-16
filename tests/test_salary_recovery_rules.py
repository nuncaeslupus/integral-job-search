"""Rules inside `integral.salary_recovery`, pinned to exact values.

Companion to `test_salary_recovery.py`, written against surviving `mutmut`
mutants: band validity at its edges, currency reading, house-estimate
thresholds, donor eligibility, batch bookkeeping, and the three self-checks
shown to notice a broken rule (a check that cannot fail certifies nothing).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from integral import salary_recovery as sr
from integral.offers import Offer, Salary, compute_offer_id
from integral.salary_recovery import (
    _MONEY,
    HOUSE_ESTIMATE_MINIMUM,
    Recovered,
    RecoveryReport,
    SalaryRecoveryError,
    _band_defect,
    _currency_of,
    _disqualified,
    _usable_donor,
    _without_exclusions,
    band_in_text,
    bounds_for,
    house_estimate_bands,
    recover,
    recover_all,
)


def _offer(source: str, text: str, salary: Salary | None = None) -> Offer:
    return Offer(id=compute_offer_id(text), source=source, text=text, salary=salary)


def _sal(
    low: float | None = 50000,
    high: float | None = None,
    currency: str | None = "EUR",
    period: Any = "year",
    stated: bool = True,
) -> Salary:
    return Salary.model_construct(
        min=low, max=high, currency=currency, period=period, stated=stated
    )


# --- bounds and band validity ---------------------------------------------


def test_bounds_scale_with_the_currency_and_default_to_annual() -> None:
    assert bounds_for("year", "EUR") == (5_000.0, 1_000_000.0)
    assert bounds_for(None, "eur ") == (5_000.0, 1_000_000.0)
    assert bounds_for("month", "GBP") == pytest.approx((300.0 * 0.85, 100_000.0 * 0.85))
    assert bounds_for("hour", "USD") == pytest.approx((3.0 * 1.1, 1_000.0 * 1.1))
    assert bounds_for("day", "XXX") is None
    assert bounds_for("day", None) is None
    assert bounds_for("fortnight", "EUR") is None  # type: ignore[arg-type]


def test_a_band_with_no_figure_has_a_defect() -> None:
    assert _band_defect(_sal(None, None)) is not None


def test_a_band_with_no_currency_has_a_defect() -> None:
    assert _band_defect(_sal(currency=None)) is not None
    assert _band_defect(_sal(currency="")) is not None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_figure_has_a_defect(bad: float) -> None:
    assert _band_defect(_sal(bad)) is not None
    assert _band_defect(_sal(50000, bad)) is not None


@pytest.mark.parametrize("bad", [0, -1, -50000])
def test_a_figure_that_is_not_positive_has_a_defect(bad: float) -> None:
    assert _band_defect(_sal(bad)) is not None
    assert _band_defect(_sal(None, bad)) is not None


def test_a_floor_may_equal_its_ceiling_but_not_exceed_it() -> None:
    assert _band_defect(_sal(50000, 50000)) is None
    assert _band_defect(_sal(50001, 50000)) is not None


def test_a_missing_period_is_bounded_as_annual_and_an_unknown_one_is_refused() -> None:
    assert _band_defect(_sal(50000, period=None)) is None
    assert _band_defect(_sal(50000, period="fortnight")) is not None
    assert _band_defect(_sal(2000, period=None)) is not None  # below the annual floor


def test_a_currency_with_no_rate_has_a_defect() -> None:
    assert _band_defect(_sal(50000, currency="XXX")) is not None


@pytest.mark.parametrize(
    ("period", "currency", "low", "high"),
    [
        ("year", "EUR", 5_000.0, 1_000_000.0),
        ("month", "EUR", 300.0, 100_000.0),
        ("day", "EUR", 30.0, 5_000.0),
        ("hour", "EUR", 3.0, 1_000.0),
        ("year", "USD", 5_500.0, 1_100_000.0),
    ],
)
def test_bounds_are_inclusive_at_both_ends(
    period: str, currency: str, low: float, high: float
) -> None:
    assert _band_defect(_sal(low, high, currency, period)) is None
    assert _band_defect(_sal(low * 0.99, high, currency, period)) is not None
    assert _band_defect(_sal(low, high * 1.01, currency, period)) is not None
    assert _band_defect(_sal(None, high, currency, period)) is None
    assert _band_defect(_sal(low, None, currency, period)) is None


# --- Recovered -------------------------------------------------------------


def test_recovered_refuses_a_blank_basis_a_stated_estimate_and_a_bad_band() -> None:
    good = _sal(50000, 60000, stated=False)
    Recovered(good, "estimate", "from comparable adverts")
    with pytest.raises(SalaryRecoveryError, match="no basis"):
        Recovered(good, "duplicate", "   ")
    with pytest.raises(SalaryRecoveryError, match="stated"):
        Recovered(_sal(50000, 60000, stated=True), "estimate", "basis")
    with pytest.raises(SalaryRecoveryError, match="not a wage"):
        Recovered(_sal(10, 20, stated=False), "estimate", "basis")


def test_recovered_lets_a_stated_band_through_on_the_other_routes() -> None:
    stated = _sal(50000, 60000, stated=True)
    for route in ("advert_text", "duplicate", "detail_page"):
        Recovered(stated, route, "said so")


# --- currency reading ------------------------------------------------------


def _currency(text: str) -> str | None:
    match = _MONEY.search(text)
    assert match is not None, text
    result: str | None = _currency_of(match)
    return result


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("80,000 EUR", "EUR"),
        ("€80,000", "EUR"),
        ("80.000 €", "EUR"),
        ("£50,000", "GBP"),
        ("$80,000", "USD"),
        ("$80,000 CAD", "CAD"),
        ("CAD $80,000", "CAD"),
        ("CHF 90,000", "CHF"),
        ("80,000", None),
        ("€80,000 USD", None),
    ],
)
def test_the_currency_of_a_figure(text: str, expected: str | None) -> None:
    assert _currency(text) == expected


# --- text rules ------------------------------------------------------------


def test_without_exclusions_blanks_only_exclusion_parentheticals_at_the_same_length() -> None:
    text = "pay (excluding equity) 5 (equity grant) 6"
    out = _without_exclusions(text)
    assert out == "pay " + " " * len("(excluding equity)") + " 5 (equity grant) 6"
    assert len(out) == len(text)


def test_a_figure_governed_by_a_non_wage_noun_is_disqualified() -> None:
    text = "Salary package: we offer $100,000 in equity"
    start = text.index("$100")
    assert _disqualified(text, start, start + len("$100,000")) is True


def test_a_wage_noun_between_figure_and_disqualifier_rescues_it() -> None:
    text = "Equity is extra; base salary $130,000"
    start = text.index("$130")
    assert _disqualified(text, start, len(text)) is False
    assert _disqualified("Base $130,000 + commission", 5, 13) is False


def test_exclusion_parentheticals_do_not_disqualify_and_others_do() -> None:
    assert band_in_text("Salary $100,000 (excluding equity and bonus)") is not None
    assert band_in_text("Salary $100,000 (this is the equity component)") is None
    assert band_in_text("Salary package: we offer $100,000 in equity") is None


# --- house estimates -------------------------------------------------------


def _stamped(source: str, band: Salary, count: int, tag: str = "") -> list[Offer]:
    return [_offer(source, f"{tag}{source} advert {index} {tag}", band) for index in range(count)]


A_BAND = Salary(min=50000, max=60000, currency="EUR", period="year", stated=True)
B_BAND = Salary(min=70000, max=80000, currency="EUR", period="year", stated=True)


def test_a_band_needs_the_minimum_count_exactly() -> None:
    assert HOUSE_ESTIMATE_MINIMUM == 5
    key = sr.band_key(A_BAND)
    assert house_estimate_bands(_stamped("s", A_BAND, 5)) == {("s", key)}
    assert house_estimate_bands(_stamped("s", A_BAND, 4)) == frozenset()


def test_a_band_needs_the_fraction_exactly() -> None:
    a, b = sr.band_key(A_BAND), sr.band_key(B_BAND)
    even = _stamped("s", A_BAND, 5, "a") + _stamped("s", B_BAND, 5, "b")
    assert house_estimate_bands(even) == {("s", a), ("s", b)}  # 5 of 10 is half
    skewed = _stamped("s", A_BAND, 5, "a") + _stamped("s", B_BAND, 6, "b")
    assert house_estimate_bands(skewed) == {("s", b)}  # 5 of 11 is under half


def test_thresholds_are_parameters_and_sources_count_apart() -> None:
    offers = _stamped("one", A_BAND, 2, "x") + _stamped("two", A_BAND, 3, "y")
    key = sr.band_key(A_BAND)
    assert house_estimate_bands(offers, minimum=3, fraction=0.5) == {("two", key)}
    assert house_estimate_bands(offers, minimum=2, fraction=0.5) == {("one", key), ("two", key)}
    mixed = _stamped("s", A_BAND, 3, "a") + _stamped("s", B_BAND, 1, "b")
    assert house_estimate_bands(mixed, minimum=2, fraction=0.75) == {("s", key)}  # 3 of 4
    assert house_estimate_bands(mixed, minimum=2, fraction=0.76) == frozenset()


def test_unstated_and_missing_salaries_are_not_counted() -> None:
    unstated = A_BAND.model_copy(update={"stated": False})
    offers = _stamped("s", unstated, 6, "u") + [_offer("s", f"none {i}") for i in range(6)]
    assert house_estimate_bands(offers) == frozenset()


# --- donors ----------------------------------------------------------------


def test_a_usable_donor_states_a_real_band_that_is_not_a_house_estimate() -> None:
    key = sr.band_key(A_BAND)
    donor = _offer("d", "donor text", A_BAND)
    assert _usable_donor(donor, frozenset()) is True
    assert _usable_donor(donor, frozenset({("d", key)})) is False
    assert _usable_donor(donor, frozenset({("other", key)})) is True
    assert _usable_donor(_offer("d", "t1"), frozenset()) is False
    unstated = A_BAND.model_copy(update={"stated": False})
    assert _usable_donor(_offer("d", "t2", unstated), frozenset()) is False
    currency_only = Salary(currency="EUR", stated=True)
    assert _usable_donor(_offer("d", "t3", currency_only), frozenset()) is False
    tiny = Salary(min=100, max=200, currency="EUR", period="year", stated=True)
    assert _usable_donor(_offer("d", "t4", tiny), frozenset()) is False


def test_recover_uses_a_single_agreeing_band_and_refuses_two_that_differ() -> None:
    silent = _offer("agg", "silent advert text")
    one = _offer("a", "donor one", A_BAND)
    same = _offer("b", "donor two", A_BAND)
    other = _offer("c", "donor three", B_BAND)
    found, attempted = recover(silent, donors=[one, same])
    assert found is not None
    assert (found.route, found.donor_id, found.salary) == ("duplicate", one.id, A_BAND)
    assert attempted == ("advert_text", "duplicate")
    assert recover(silent, donors=[one, other])[0] is None
    assert recover(silent, donors=[silent])[0] is None  # an offer is not its own donor


def test_a_recipient_currency_filters_donors() -> None:
    usd = Salary(min=60000, max=70000, currency="USD", period="year", stated=True)
    recipient = _offer("agg", "silent advert", Salary(currency="EUR", stated=False))
    assert recover(recipient, donors=[_offer("a", "d1", usd)])[0] is None
    found, _ = recover(recipient, donors=[_offer("a", "d2", A_BAND)])
    assert found is not None
    assert found.salary == A_BAND


def test_a_recipient_that_already_states_a_figure_is_not_searched() -> None:
    assert recover(_offer("a", "t", A_BAND), donors=[_offer("b", "d", B_BAND)]) == (None, ())


def test_recover_tries_every_route_in_order_and_records_each() -> None:
    silent = _offer("agg", "silent advert text")
    seen: list[str] = []

    def reader(_: Offer) -> str:
        seen.append("detail")
        return ""

    def estimator(_: Offer) -> None:
        seen.append("estimate")

    found, attempted = recover(silent, detail_reader=reader, estimator=estimator)
    assert found is None
    assert attempted == ("advert_text", "duplicate", "detail_page", "estimate")
    assert seen == ["detail", "estimate"]


def test_an_estimate_needs_a_basis_and_a_sound_band_and_is_never_stated() -> None:
    silent = _offer("agg", "silent advert text")
    ok = _sal(50000, 60000, stated=True)
    found, _ = recover(silent, estimator=lambda _: (ok, "comparable adverts"))
    assert found is not None
    assert found.route == "estimate"
    assert found.salary.stated is False
    assert recover(silent, estimator=lambda _: (ok, "   "))[0] is None
    assert recover(silent, estimator=lambda _: (_sal(10, 20), "basis"))[0] is None


# --- batches ---------------------------------------------------------------

_BODY = (
    "Data engineer in Barcelona. You will own the ingestion pipeline that feeds "
    "our analytics platform, working in Python and dbt against a Postgres "
    "warehouse. We are looking for someone comfortable with schema design, with "
    "orchestration, and with the parts of the job nobody puts in an advert. "
    "Hybrid, two days a week in the office near Plaça Catalunya."
)


def test_a_band_in_a_silent_copys_text_donates_to_its_twin() -> None:
    texty = _offer("one", _BODY + " Salary: 42.000 € - 52.000 € brutos anuales.")
    twin = _offer("two", _BODY + " Apply through our portal for more information.")
    report = recover_all([texty, twin])
    assert report.silent == (texty.id, twin.id)
    assert report.recovered[texty.id].route == "advert_text"
    assert report.recovered[twin.id].route == "duplicate"
    assert report.recovered[twin.id].donor_id == texty.id
    assert report.dropped == ()
    assert report.attempted[texty.id] == ("advert_text",)
    assert report.attempted[twin.id] == ("advert_text", "duplicate")


def test_a_house_estimate_is_not_donated_through_a_batch() -> None:
    house = Salary(min=80000, max=150000, currency="USD", period="year", stated=True)
    stamped = [
        _offer(
            "houseboard",
            f"Remote engineering role number {i}, working across our platform team.",
            house,
        )
        for i in range(HOUSE_ESTIMATE_MINIMUM)
    ]
    donor = _offer("houseboard", _BODY + " Salary line.", house)
    twin = _offer("other", _BODY + " Apply through our portal.")
    report = recover_all([*stamped, donor, twin])
    assert ("houseboard", sr.band_key(house)) in report.house_bands
    assert report.silent == (twin.id,)
    assert report.dropped == (twin.id,)
    assert report.recovered == {}


def test_routes_missed_lists_untried_routes_for_dropped_offers_only() -> None:
    report = RecoveryReport(
        recovered={},
        attempted={"a": ("advert_text",), "b": ("advert_text", "duplicate"), "c": ()},
        dropped=("a", "b"),
        silent=("a", "b", "c"),
        house_bands=frozenset(),
    )
    assert report.routes_missed(("advert_text", "duplicate", "detail_page")) == {
        "a": ("duplicate", "detail_page"),
        "b": ("detail_page",),
    }
    assert report.routes_missed(("advert_text",)) == {}


def test_corpus_offers_dedupe_by_text_and_default_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ads = [
        {"text": "first", "source": "s1"},
        {"text": "first", "source": "s2"},
        {"text": "second"},
        {"text": "third", "source": "s3"},
    ]
    monkeypatch.setattr(sr, "load_ads", lambda: ads)
    offers = sr.corpus_offers()
    assert [(o.source, o.text) for o in offers] == [
        ("s1", "first"),
        ("corpus", "second"),
        ("s3", "third"),
    ]
    assert all(o.id == compute_offer_id(o.text) for o in offers)
    assert all(o.salary is None for o in offers)


# --- the self-checks notice a broken rule ---------------------------------


def test_the_real_checks_find_nothing_wrong() -> None:
    assert sr._check_estimate() == (0, sr._ESTIMATE_CHECKS, [])
    assert sr._check_duplicate_join() == (0, 11, [])
    assert sr._check_wording()[0:2] == (0, len(sr.WORDING_CASES))


def _has(defects: list[str], fragment: str) -> bool:
    return any(fragment in defect for defect in defects)


def test_check_wording_flags_a_misread_and_a_set_below_the_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases = [("en", "Salary: nothing here", _sal(1, 2))]
    monkeypatch.setattr(sr, "WORDING_CASES", cases)
    monkeypatch.setattr(sr, "MINIMUM_WORDING_CASES", 1)
    count, seen, defects = sr._check_wording()
    assert (count, seen) == (1, 1)
    assert _has(defects, "[en]")
    # At the floor exactly: no floor defect.
    monkeypatch.setattr(sr, "WORDING_CASES", [("en", "No pay mentioned", None)])
    assert sr._check_wording() == (0, 1, [])
    monkeypatch.setattr(sr, "MINIMUM_WORDING_CASES", 2)
    count, _, defects = sr._check_wording()
    assert count == 1
    assert _has(defects, "floor")


def test_check_estimate_notices_each_way_an_estimate_can_lie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    liar = SimpleNamespace(salary=_sal(1, 2, stated=True), basis="  ", route="estimate")
    monkeypatch.setattr(sr, "recover", lambda offer, **kw: (liar, ()))
    monkeypatch.setattr(sr, "applied", lambda offer, found: offer)
    monkeypatch.setattr(sr, "_salary", lambda offer: "no marker here")
    monkeypatch.setattr(sr, "Recovered", lambda *a, **k: None)
    count, total, defects = sr._check_estimate()
    assert total == sr._ESTIMATE_CHECKS
    assert _has(defects, "Salary(stated=True)")
    assert _has(defects, "no basis")
    assert _has(defects, "without its marker")
    assert _has(defects, "not recorded as attempted")
    assert sum(_has([d], "no wage could be") for d in defects) == len(sr._IMPOSSIBLE_BANDS)
    assert _has(defects, "recovered anyway")
    assert count == len(defects)


def test_check_estimate_notices_an_estimator_that_produces_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sr, "recover", lambda offer, **kw: (None, ()))
    count, total, defects = sr._check_estimate()
    assert (count, total) == (1, sr._ESTIMATE_CHECKS)
    assert _has(defects, "produced nothing")


def test_check_estimate_notices_a_batch_ended_by_one_bad_estimate_and_a_lost_sound_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(*args: object, **kwargs: object) -> None:
        raise SalaryRecoveryError("boom")

    monkeypatch.setattr(sr, "recover_all", explode)
    _, _, defects = sr._check_estimate()
    assert _has(defects, "ended the whole batch")
    empty = RecoveryReport({}, {}, (), (), frozenset())
    monkeypatch.setattr(sr, "recover_all", lambda *a, **k: empty)
    _, _, defects = sr._check_estimate()
    assert _has(defects, "discarded alongside")
    assert not _has(defects, "ended the whole batch")


def test_check_duplicate_join_notices_a_house_estimate_that_is_not_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sr, "house_estimate_bands", lambda offers: frozenset())
    _, total, defects = sr._check_duplicate_join()
    assert total == 11
    assert _has(defects, "was not detected")
    assert _has(defects, "house estimate was consumed")


def test_check_duplicate_join_notices_each_unsafe_donation(monkeypatch: pytest.MonkeyPatch) -> None:
    # A recover that donates whatever it is offered.
    def greedy(offer: Offer, *, donors: Any = (), **kw: Any) -> Any:
        donor = donors[0]
        found = SimpleNamespace(route="duplicate", donor_id=donor.id, salary=donor.salary)
        return found, ("advert_text", "duplicate")

    monkeypatch.setattr(sr, "recover", greedy)
    count, _, defects = sr._check_duplicate_join()
    assert _has(defects, "house estimate was consumed")
    assert _has(defects, "salaryFrom: 0")
    assert _has(defects, "contradict each other")
    assert _has(defects, "contradicted the recipient's currency")
    assert _has(defects, "no currency was consumed")
    assert _has(defects, "non-finite donor band")
    assert not _has(defects, "demoted")
    assert count == len(defects)


def test_check_duplicate_join_notices_a_donor_that_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    real = sr.recover

    def raising(offer: Offer, *, donors: Any = (), **kw: Any) -> Any:
        if donors and donors[0].source == "brokenboard":
            raise SalaryRecoveryError("not a wage")
        return real(offer, donors=donors, **kw)

    monkeypatch.setattr(sr, "recover", raising)
    _, _, defects = sr._check_duplicate_join()
    assert _has(defects, "raised instead of being skipped")


def test_check_duplicate_join_notices_a_demoted_duplicate_and_a_missing_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = sr.recover

    def demote(offer: Offer, **kw: Any) -> Any:
        found: Any
        found, tried = real(offer, **kw)
        if found is not None and found.route == "duplicate":
            found = SimpleNamespace(
                route="duplicate",
                donor_id=found.donor_id,
                salary=found.salary.model_copy(update={"stated": False}),
            )
        return found, tried

    monkeypatch.setattr(sr, "recover", demote)
    _, _, defects = sr._check_duplicate_join()
    assert _has(defects, "demoted to an estimate")
    monkeypatch.setattr(sr, "recover", lambda offer, **kw: (None, ()))
    _, _, defects = sr._check_duplicate_join()
    assert _has(defects, "did not supply the silent copy")


def test_check_duplicate_join_notices_a_poisoned_donation(monkeypatch: pytest.MonkeyPatch) -> None:
    real = sr.band_in_text
    equity = Salary(min=250000, currency="USD", period="year", stated=True)
    monkeypatch.setattr(sr, "band_in_text", lambda t: equity if "equity" in t else real(t))
    _, _, defects = sr._check_duplicate_join()
    assert _has(defects, "equity grant")


def _ad(text: str, source: str = "s", language: str = "en") -> dict[str, str]:
    return {"text": text, "source": source, "language": language}


def test_check_corpus_counts_languages_and_flags_our_own_house_estimate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ads = [
        _ad(f"Role {i}. Salary: 40.000 € - 50.000 € brutos anuales.", "stamp", "es")
        for i in range(5)
    ]
    ads += [
        _ad("Un rol sin cifra. Compensation talk later.", "other", "ca"),
        _ad("Pay in $ discussed."),
    ]
    monkeypatch.setattr(sr, "load_ads", lambda: ads)
    monkeypatch.setattr(sr, "MINIMUM_CORPUS_ADS", len(ads))
    report = recover_all(sr.corpus_offers())
    count, seen, defects, census = sr._check_corpus(report)
    assert seen == len(ads)
    assert census["es"] == {"read": 5, "mentions_money": 5, "recovered": 5}
    assert census["ca"] == {"read": 1, "mentions_money": 0, "recovered": 0}
    assert census["en"] == {"read": 1, "mentions_money": 1, "recovered": 0}
    assert count == 1 and len(defects) == 1
    assert "stamp" in defects[0]
    # One fewer than the minimum is not a house estimate; and the ad floor bites.
    monkeypatch.setattr(sr, "load_ads", lambda: ads[1:])
    count, _, defects, _ = sr._check_corpus(recover_all(sr.corpus_offers()))
    assert count == 1
    assert _has(defects, "floor")


def test_check_corpus_sorts_an_unlisted_language_into_its_own_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ads = [_ad("Salary: 40.000 € - 50.000 € brutos anuales.", "x", "fr")]
    monkeypatch.setattr(sr, "load_ads", lambda: ads)
    monkeypatch.setattr(sr, "MINIMUM_CORPUS_ADS", 1)
    count, _, _, census = sr._check_corpus(recover_all(sr.corpus_offers()))
    assert count == 0
    assert census["fr"] == {"read": 1, "mentions_money": 1, "recovered": 1}
    assert census["es"] == {"read": 0, "mentions_money": 0, "recovered": 0}


def test_check_drop_discipline_reports_misses_and_unproductive_routes() -> None:
    def rec(route: Any) -> Recovered:
        return Recovered(_sal(50000, 60000, stated=route != "estimate"), route, "basis")

    report = RecoveryReport(
        recovered={"r1": rec("advert_text"), "r2": rec("duplicate")},
        attempted={
            "d": ("advert_text",),
            "r1": ("advert_text",),
            "r2": ("advert_text", "duplicate"),
        },
        dropped=("d",),
        silent=("d", "r1", "r2"),
        house_bands=frozenset(),
    )
    missed, seen, defects, by_route = sr._check_drop_discipline(report)
    assert (missed, seen) == (1, 9)
    assert by_route == {"advert_text": 1, "duplicate": 1, "detail_page": 0}
    assert len(defects) == 1
    assert "d was dropped without trying duplicate, detail_page" in defects[0]

    empty = RecoveryReport({}, {}, (), (), frozenset())
    missed, seen, defects, by_route = sr._check_drop_discipline(empty)
    assert (missed, seen) == (0, 0)
    assert by_route == {"advert_text": 0, "duplicate": 0, "detail_page": 0}
    assert len(defects) == 3
    assert _has(defects, "none of them ever recovered")
    assert _has(defects, "advert_text route")
    assert _has(defects, "duplicate route")


def test_a_stated_field_is_not_overwritten_by_a_different_band_in_the_text() -> None:
    # The field says 60-70k; the body says 42-52k. The donor pool keeps the field.
    field = Salary(min=60000, max=70000, currency="EUR", period="year", stated=True)
    donor = _offer("one", _BODY + " Salary: 42.000 € - 52.000 € brutos anuales.", field)
    twin = _offer("two", _BODY + " Apply through our portal for more information.")
    report = recover_all([donor, twin])
    assert report.silent == (twin.id,)
    assert report.recovered[twin.id].salary == field
