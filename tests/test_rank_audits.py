"""Audits in `integral.rank`: hand-built rankings with exact expected counts.

Each case plants one defect (or none) and asserts the exact field the audit
reports, so a boundary comparison, a skipped offer or a swapped branch changes
a number. Written against surviving `mutmut` mutants of `dominance_violations`,
`ordering_defects`, `require_pay_coherence`, `_reference_interval`, `measure`
and `measure_exclusions`.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from integral import rank as rank_module
from integral.rank import (
    Candidate,
    PayBand,
    RankingError,
    _reference_interval,
    dominance_violations,
    excluded_offers_without_a_reason,
    measure,
    measure_exclusions,
    ordering_defects,
    point_band,
    require_pay_coherence,
)

INF = float("inf")


def _c(offer_id: str, salary: float | None, remote: float | None = None) -> Candidate:
    scores = {} if remote is None else {"remote": remote}
    return Candidate(
        offer_id=offer_id,
        salary_per_month=salary,
        scores=scores,
        unknown=frozenset() if remote is not None else frozenset({"remote"}),
        pay=point_band(salary, "EUR"),
    )


A = _c("A", 3000.0, 1.0)
B = _c("B", 2000.0, 0.0)  # dominated by A and by C
C = _c("C", 3500.0, 0.5)  # not dominated by A (pays more)
CANDS = [A, B, C]


#: `remote` priced positively, so the audit knows which way is better on it.
UP = {
    "currency": "EUR",
    "part_worths": {"remote": {"utility_per_unit": 0.1, "salary_equivalent_per_month": 100.0}},
}


def _ranking(pareto: list[str], dominated: dict[str, str] | None = None) -> dict[str, object]:
    return {"dimensions": ["remote"], "pareto": pareto, "dominated": dominated or {}}


# --- dominance_violations -------------------------------------------------


def test_a_well_formed_partition_has_no_violations() -> None:
    ranking = _ranking(["A", "C"], {"B": "dominated_by:A"})
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 0


def test_a_dominated_offer_left_on_the_frontier_counts_once() -> None:
    assert dominance_violations(_ranking(["A", "B", "C"]), CANDS, UP, currency="EUR") == 1


def test_a_collapser_that_does_not_dominate_is_a_violation() -> None:
    # C does not dominate A (A scores higher on remote); B is rightly collapsed by A.
    ranking = _ranking(["C"], {"A": "dominated_by:C", "B": "dominated_by:A"})
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 1


def test_a_collapser_that_is_not_a_candidate_is_a_violation() -> None:
    ranking = _ranking(["A", "C"], {"B": "dominated_by:nobody"})
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 1


def test_a_collapsed_offer_that_is_not_a_candidate_is_a_violation() -> None:
    ranking = _ranking(["A", "C"], {"B": "dominated_by:A", "ghost": "dominated_by:A"})
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 1


def test_an_offer_in_both_lists_counts_for_each_defect() -> None:
    # On the frontier although A dominates it (1), collapsed correctly (0), listed twice (1).
    ranking = _ranking(["A", "C", "B"], {"B": "dominated_by:A"})
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 2


def test_an_offer_in_neither_list_counts_once_each() -> None:
    assert dominance_violations(_ranking(["A"]), CANDS, UP, currency="EUR") == 2
    assert dominance_violations(_ranking(["A", "C"]), CANDS, UP, currency="EUR") == 1


def test_published_ids_that_are_not_candidates_each_count_and_do_not_stop_the_audit() -> None:
    # Two ghosts, then B (dominated by A), then the real frontier. Every one is counted.
    ranking = _ranking(["ghost1", "ghost2", "B", "A", "C"])
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 3


def test_a_ghost_alone_counts_exactly_one() -> None:
    ranking = _ranking(["ghost", "A", "C"], {"B": "dominated_by:A"})
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 1


WEIGHTS_NEG = {
    "currency": "EUR",
    "part_worths": {"remote": {"utility_per_unit": -0.1, "salary_equivalent_per_month": -100.0}},
}


def test_signs_come_from_the_weights_the_audit_is_given() -> None:
    # Remote is priced negatively, so A (more remote, more pay) and B (less, pays less)
    # no longer dominate one another: both stay on the frontier.
    ranking = _ranking(["A", "B"])
    assert dominance_violations(ranking, [A, B], WEIGHTS_NEG, currency="EUR") == 0
    # Priced positively, A collapses B; with no weights nothing says which way is better.
    assert dominance_violations(ranking, [A, B], UP, currency="EUR") == 1
    assert dominance_violations(ranking, [A, B]) == 0


def test_stated_prices_without_a_currency_for_the_audit_are_refused() -> None:
    weights = {"currency": "EUR", "stated_part_worths": {"remote": {"currency": "EUR"}}}
    with pytest.raises(RankingError):
        dominance_violations(_ranking(["A", "C"], {"B": "dominated_by:A"}), CANDS, weights)


def test_the_audit_currency_must_match_the_one_the_ranking_publishes() -> None:
    ranking = {**_ranking(["A", "C"], {"B": "dominated_by:A"}), "currency": "EUR"}
    assert dominance_violations(ranking, CANDS, UP, currency="EUR") == 0
    with pytest.raises(RankingError):
        dominance_violations(ranking, CANDS, UP, currency="USD")
    # An explicit None is a real answer, and differs from the published EUR.
    with pytest.raises(RankingError):
        dominance_violations(ranking, CANDS, UP, currency=None)
    # A ranking that publishes no currency has nothing to disagree with.
    assert (
        dominance_violations(_ranking(["A", "C"], {"B": "dominated_by:A"}), CANDS, UP, "USD") == 0
    )


# --- require_pay_coherence ------------------------------------------------


def _paid(offer_id: str, salary: float | None, band: PayBand | None) -> Candidate:
    return Candidate(offer_id=offer_id, salary_per_month=salary, scores={}, pay=band)


EUR = "EUR"


def test_a_point_inside_its_band_passes_and_the_edges_are_inclusive() -> None:
    inside = [
        _paid("lo", 3000.0, PayBand(3000.0, 4000.0, EUR)),
        _paid("hi", 4000.0, PayBand(3000.0, 4000.0, EUR)),
        _paid("mid", 3500.0, PayBand(3000.0, 4000.0, EUR)),
    ]
    require_pay_coherence(inside, EUR)
    require_pay_coherence(inside, None)


@pytest.mark.parametrize("salary", [2999.99, 4000.01])
def test_a_point_outside_its_band_is_refused(salary: float) -> None:
    with pytest.raises(RankingError, match="band"):
        require_pay_coherence([_paid("x", salary, PayBand(3000.0, 4000.0, EUR))], EUR)


def test_a_band_with_no_point_is_refused_in_the_rankings_currency() -> None:
    with pytest.raises(RankingError, match="no point reading"):
        require_pay_coherence([_paid("x", None, PayBand(3000.0, 4000.0, EUR))], EUR)
    with pytest.raises(RankingError, match="no point reading"):
        require_pay_coherence([_paid("x", None, PayBand(3000.0, 4000.0, EUR))], None)


def test_a_foreign_band_with_no_point_is_skipped_and_the_scan_goes_on() -> None:
    foreign = _paid("usd", None, PayBand(1.0, 2.0, "USD"))
    bad = _paid("bad", None, PayBand(3000.0, 4000.0, EUR))
    with pytest.raises(RankingError, match="bad"):
        require_pay_coherence([foreign, bad], EUR)
    # The same foreign candidate on its own is let through.
    require_pay_coherence([foreign], EUR)


def test_a_bandless_candidate_with_no_point_is_skipped_and_the_scan_goes_on() -> None:
    silent = _paid("silent", None, None)
    bad = _paid("bad", 9000.0, PayBand(3000.0, 4000.0, EUR))
    with pytest.raises(RankingError, match="bad"):
        require_pay_coherence([silent, bad], EUR)
    require_pay_coherence([silent], EUR)


def test_a_point_needs_a_band_in_the_rankings_currency() -> None:
    with pytest.raises(RankingError, match="no band"):
        require_pay_coherence([_paid("x", 3000.0, None)], EUR)
    with pytest.raises(RankingError, match="USD band"):
        require_pay_coherence([_paid("x", 3000.0, PayBand(3000.0, 3000.0, "USD"))], EUR)


def test_without_a_currency_the_points_must_agree_on_one() -> None:
    eur = _paid("e", 3000.0, PayBand(3000.0, 3000.0, EUR))
    usd = _paid("u", 3000.0, PayBand(3000.0, 3000.0, "USD"))
    with pytest.raises(RankingError, match="no currency"):
        require_pay_coherence([eur, usd], None)
    with pytest.raises(RankingError, match="no band"):
        require_pay_coherence([eur, _paid("n", 3000.0, None)], None)
    require_pay_coherence([eur, _paid("e2", 3100.0, PayBand(3000.0, 3200.0, EUR))], None)
    # A band with no point does not count as a unit.
    require_pay_coherence([eur, _paid("q", None, None)], None)


# --- _reference_interval --------------------------------------------------


def test_reference_interval_enumerates_unknown_priced_dimensions_at_the_bounds() -> None:
    priced = {"a": 100.0, "b": 50.0, "c": 10.0}
    cand = Candidate("x", 1000.0, scores={"a": 2.0}, unknown=frozenset({"b", "c"}))
    # base 200; unknowns b, c each swing by their price at +-SCORE_BOUND (1.0).
    assert _reference_interval(cand, priced) == (1000.0 + 200.0 - 60.0, 1000.0 + 200.0 + 60.0)


def test_reference_interval_scales_by_the_bound_not_by_the_inverse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rank_module, "SCORE_BOUND", 2.0)
    cand = Candidate("x", 1000.0, scores={}, unknown=frozenset({"b"}))
    assert _reference_interval(cand, {"b": 50.0}) == (900.0, 1100.0)


def test_reference_interval_without_a_salary() -> None:
    priced = {"a": 100.0, "b": 50.0}
    scored = Candidate("x", None, scores={"a": 2.0}, unknown=frozenset({"b"}))
    assert _reference_interval(scored, priced) == (150.0, INF)
    bare = Candidate("y", None, scores={}, unknown=frozenset({"a", "b"}))
    assert _reference_interval(bare, priced) == (-INF, INF)


# --- ordering_defects -----------------------------------------------------


def _ordered(
    spans: Mapping[str, tuple[float | None, float | None] | None],
    ties: list[list[str]] | None = None,
    incomparable: dict[str, list[str]] | None = None,
    pareto: list[str] | None = None,
) -> dict[str, object]:
    ranking: dict[str, object] = {
        "pareto": pareto if pareto is not None else list(spans),
        "order_basis": {
            name: {"low": span[0], "high": span[1]}
            for name, span in spans.items()
            if span is not None
        },
    }
    if ties is not None:
        ranking["ties"] = [{"offer_ids": ids} for ids in ties]
    if incomparable is not None:
        ranking["incomparable"] = [
            {"offer_id": k, "cannot_be_ordered_against": v} for k, v in incomparable.items()
        ]
    return ranking


def _defects(**fields: int) -> dict[str, int]:
    base = {
        "offers": 0,
        "unlabelled": 0,
        "unreported": 0,
        "inversions": 0,
        "mismatched": 0,
        "offers_ordered_by_id": 0,
    }
    return {**base, **fields}


def test_a_clean_order_has_no_defects() -> None:
    ranking = _ordered({"x": (20.0, 30.0), "y": (0.0, 10.0)})
    assert ordering_defects(ranking) == _defects(offers=2)


def test_a_lower_offer_wholly_above_is_an_inversion() -> None:
    ranking = _ordered({"x": (0.0, 10.0), "y": (20.0, 30.0)})
    assert ordering_defects(ranking) == _defects(offers=2, inversions=2, offers_ordered_by_id=2)


def test_touching_intervals_are_unreported_overlap_not_an_inversion() -> None:
    ranking = _ordered({"x": (0.0, 10.0), "y": (10.0, 20.0)})
    assert ordering_defects(ranking) == _defects(offers=2, unreported=2, offers_ordered_by_id=2)


def test_overlap_is_also_unreported_when_the_lower_starts_inside_and_when_nested() -> None:
    inside = _ordered({"x": (0.0, 10.0), "y": (5.0, 20.0)})
    assert ordering_defects(inside)["unreported"] == 2
    nested = _ordered({"x": (0.0, 100.0), "y": (40.0, 50.0)})
    assert ordering_defects(nested)["unreported"] == 2
    # first ends before second starts only just: no overlap, in order.
    apart = _ordered({"x": (11.0, 20.0), "y": (0.0, 10.0)})
    assert ordering_defects(apart)["unreported"] == 0


def test_a_second_interval_that_ends_exactly_where_the_first_starts_is_an_overlap() -> None:
    ranking = _ordered({"x": (10.0, 20.0), "y": (0.0, 10.0)})
    assert ordering_defects(ranking) == _defects(offers=2, unreported=2, offers_ordered_by_id=2)


def test_open_bounds_read_as_infinite() -> None:
    open_low = _ordered({"x": (None, 5.0), "y": (None, 3.0)})
    assert ordering_defects(open_low)["unreported"] == 2
    open_high = _ordered({"x": (0.0, None), "y": (100.0, None)})
    assert ordering_defects(open_high)["unreported"] == 2
    # An unbounded top still places the offer above a bounded lower one.
    ranking = _ordered({"x": (50.0, None), "y": (0.0, 10.0)})
    assert ordering_defects(ranking) == _defects(offers=2)


def test_a_tie_group_containing_both_reports_the_overlap_and_one_member_does_not() -> None:
    spans = {"x": (0.0, 10.0), "y": (5.0, 15.0), "z": (100.0, 200.0)}
    both = _ordered(dict(spans), ties=[["x", "y"]], pareto=["z", "x", "y"])
    assert ordering_defects(both)["unreported"] == 0
    one = _ordered(dict(spans), ties=[["x", "z"]], pareto=["z", "x", "y"])
    assert ordering_defects(one)["unreported"] == 2


def test_incomparable_pairs_are_symmetric_and_exact() -> None:
    spans = {"z": (100.0, 200.0), "x": (0.0, 10.0), "y": (5.0, 15.0), "w": (8.0, 12.0)}
    ranking = _ordered(spans, incomparable={"y": ["x"]})
    # x-y is declared (from y's side); x-w and y-w overlap undeclared.
    defects = ordering_defects(ranking)
    assert defects["unreported"] == 3
    assert defects["inversions"] == 0
    declared = _ordered(spans, incomparable={"y": ["x", "w"], "x": ["w"]})
    assert ordering_defects(declared)["unreported"] == 0


def test_an_offer_with_no_reading_is_unlabelled_and_the_rest_are_still_audited() -> None:
    ranking = _ordered(
        {"u": None, "x": (0.0, 10.0), "y": (20.0, 30.0)},
        pareto=["u", "x", "y"],
    )
    assert ordering_defects(ranking) == _defects(
        offers=3, unlabelled=1, inversions=2, offers_ordered_by_id=3
    )


def test_a_ranking_with_no_basis_ties_or_incomparable_is_all_unlabelled() -> None:
    assert ordering_defects({"pareto": ["x", "y"]}) == _defects(
        offers=2, unlabelled=2, offers_ordered_by_id=2
    )


def test_an_unlabelled_pair_with_a_labelled_one_does_not_raise() -> None:
    ranking = _ordered({"x": None, "y": (0.0, 1.0)}, pareto=["x", "y"])
    assert ordering_defects(ranking)["unlabelled"] == 1


def test_published_spans_are_compared_with_the_candidates_own_readings() -> None:
    priced = {"remote": 100.0}
    x = Candidate("x", 1000.0, scores={"remote": 1.0})
    y = Candidate("y", 500.0, scores={"remote": 1.0})
    # x: (1100, 1100), y: (600, 600). Publish x honestly and y with a wrong span.
    honest = _ordered({"x": (1100.0, 1100.0), "y": (600.0, 600.0)})
    assert ordering_defects(honest, [x, y], priced) == _defects(offers=2)
    wrong = _ordered({"x": (1100.0, 1100.0), "y": (2000.0, 2000.0)})
    # Audited on the candidate's reading, y is below x: no inversion, one mismatch.
    assert ordering_defects(wrong, [x, y], priced) == _defects(
        offers=2, mismatched=1, offers_ordered_by_id=1
    )
    # Published spans alone would read it as an inversion.
    assert ordering_defects(wrong)["inversions"] == 2


def test_a_candidate_reading_replaces_the_published_one_in_the_comparison() -> None:
    priced = {"remote": 100.0}
    x = Candidate("x", 500.0, scores={"remote": 1.0})  # really 600
    y = Candidate("y", 1000.0, scores={"remote": 1.0})  # really 1100
    published = _ordered({"x": (5000.0, 5000.0), "y": (10.0, 10.0)})
    defects = ordering_defects(published, [x, y], priced)
    assert defects["mismatched"] == 2
    assert defects["inversions"] == 2  # y (1100) is above x (600) though listed second


def test_offers_without_candidates_are_not_checked_for_mismatch() -> None:
    priced = {"remote": 100.0}
    x = Candidate("x", 1000.0, scores={"remote": 1.0})
    ranking = _ordered({"x": (1100.0, 1100.0), "y": (0.0, 5.0)})
    assert ordering_defects(ranking, [x], priced)["mismatched"] == 0


# --- measure / measure_exclusions ----------------------------------------


def test_measure_reports_the_fixture_numbers() -> None:
    assert measure() == {
        "pareto_dominance_violations": 0,
        "violation_detected_when_planted": 1,
        "offers_ranked": 6,
        "frontier_size": 5,
        "collapsed": 1,
        "offers_without_a_total": 2,
        "level": "L2",
        "level_without_weights": "L1",
    }


def test_measure_exclusions_reports_the_fixture_numbers() -> None:
    measured = measure_exclusions()
    excluded = measured.pop("excluded")
    assert [entry["reason"] for entry in excluded] == ["citizenship"]
    assert measured == {
        "excluded_offers_shown_without_a_reason": 0,
        "excluded_offers_shown_without_a_reason_evaluated": 1,
        "excluded_offers_evaluated": 2,
        "violation_detected_when_planted": 1,
        "excluded_offers_reaching_the_frontier": 0,
        "flagged_offers_evaluated": 1,
        "flagged_offers_still_ranked": 1,
        "gate_status": "measured",
    }


def test_measure_exclusions_is_unmeasured_when_nothing_is_excluded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rank_module, "_FIXTURE_READINGS", ())
    measured = measure_exclusions()
    assert measured["gate_status"] == "unmeasured"
    assert measured["excluded_offers_shown_without_a_reason"] == -1
    assert measured["excluded_offers_shown_without_a_reason_evaluated"] == 0
    assert measured["excluded_offers_evaluated"] == 0
    assert measured["excluded"] == []


def test_an_exclusion_needs_both_a_reason_and_a_nonblank_quote() -> None:
    entries = [
        {"offer_id": "ok", "reason": "r", "quote": "q"},
        {"offer_id": "no-quote", "reason": "r", "quote": None},
        {"offer_id": "blank", "reason": "r", "quote": "   "},
        {"offer_id": "no-reason", "reason": "", "quote": "q"},
        {"offer_id": "missing", "quote": "q"},
    ]
    assert excluded_offers_without_a_reason({"excluded": entries}) == 4
    assert excluded_offers_without_a_reason({}) == 0


def test_inversions_accumulate_across_every_pair() -> None:
    ranking = _ordered({"x": (0.0, 1.0), "y": (10.0, 11.0), "z": (20.0, 21.0)})
    defects = ordering_defects(ranking)
    assert defects["inversions"] == 3
    assert defects["offers_ordered_by_id"] == 3
