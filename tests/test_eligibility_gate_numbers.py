"""Gate verdicts in `integral.eligibility`: exact counts on hand-built readings.

Written against surviving `mutmut` mutants of `measure`, `probe`,
`filter_eligible` and the `_unmeasured*` shapes. The point of each gate is that
an empty or clean input never reads as a clean zero, and that a violation is
counted on exactly the readings the docstrings name.
"""

from __future__ import annotations

from integral import eligibility
from integral.eligibility import (
    PROBES,
    CandidateEligibility,
    filter_eligible,
    measure,
    measure_quote_provenance,
    probe,
)
from integral.offers import Offer, compute_offer_id


def _reading(name: str, actual: str, *, disq: bool, quote: str | None = None) -> dict[str, object]:
    return {
        "name": name,
        "expected": "FAIL",
        "actual": actual,
        "reason": None,
        "quote": quote,
        "is_disqualification": disq,
        "match": actual == "FAIL",
    }


def test_measure_counts_only_disqualification_probes_that_were_not_failed() -> None:
    readings = [
        _reading("fail", "FAIL", disq=True),
        _reading("flag", "FLAG", disq=True, quote="q"),
        _reading("pass", "PASS", disq=True),
        _reading("silence", "PASS", disq=False),
    ]
    measured = measure(readings)
    assert measured["gate_status"] == "measured"
    assert measured["offers_ranked_despite_a_stated_disqualification"] == 2
    assert measured["offers_ranked_despite_a_stated_disqualification_evaluated"] == 3
    assert measured["probes_run"] == 4
    assert measured["readings"] == readings
    assert measured["violations"] == [
        "flag: expected FAIL, got FLAG (quote: 'q')",
        "pass: expected FAIL, got PASS (quote: None)",
    ]


def test_measure_with_every_disqualification_failed_is_a_measured_zero() -> None:
    measured = measure([_reading("a", "FAIL", disq=True), _reading("b", "PASS", disq=False)])
    assert measured["gate_status"] == "measured"
    assert measured["offers_ranked_despite_a_stated_disqualification"] == 0
    assert measured["offers_ranked_despite_a_stated_disqualification_evaluated"] == 1
    assert measured["violations"] == []


def test_measure_is_unmeasured_without_a_disqualification_probe() -> None:
    readings = [_reading("silence", "PASS", disq=False)]
    measured = measure(readings)
    assert measured == {
        "offers_ranked_despite_a_stated_disqualification": -1,
        "offers_ranked_despite_a_stated_disqualification_evaluated": 0,
        "probes_run": 1,
        "gate_status": "unmeasured",
        "unmeasured_reason": measured["unmeasured_reason"],
        "readings": readings,
    }
    assert measured["unmeasured_reason"]


def test_probe_reports_every_case_with_what_it_produced() -> None:
    results = probe()
    assert [r["name"] for r in results] == [case.name for case in PROBES]
    for case, result in zip(PROBES, results, strict=True):
        reading = eligibility.evaluate_text(case.name, case.text, case.candidate)
        assert result == {
            "name": case.name,
            "expected": case.expected,
            "actual": reading.verdict,
            "reason": reading.reason,
            "quote": reading.quote,
            "is_disqualification": case.is_disqualification,
            "match": reading.verdict == case.expected,
        }
    assert all(result["match"] for result in results)
    assert any(r["is_disqualification"] for r in results)
    assert any(not r["is_disqualification"] for r in results)


def test_measure_defaults_to_the_probe_readings() -> None:
    assert measure()["readings"] == probe()
    assert measure()["probes_run"] == len(PROBES)


def _qp(name: str, verdict: str, quoted: bool, quote: str | None = None) -> dict[str, object]:
    return {"name": name, "verdict": verdict, "quoted": quoted, "quote": quote}


def test_quote_provenance_counts_fail_and_flag_without_a_quote_and_ignores_pass() -> None:
    readings = [
        _qp("a", "FAIL", True, "x"),
        _qp("b", "FLAG", False),
        _qp("c", "FAIL", False),
        _qp("d", "PASS", False),
    ]
    measured = measure_quote_provenance(readings)
    assert measured["gate_status"] == "measured"
    assert measured["disqualification_verdicts_without_quoted_wording"] == 2
    assert measured["disqualification_verdicts_without_quoted_wording_evaluated"] == 3
    assert measured["disqualification_verdicts_evaluated"] == 3
    assert measured["violations"] == [
        "b: verdict FLAG quote=None",
        "c: verdict FAIL quote=None",
    ]
    assert measured["readings"] == readings


def test_quote_provenance_is_unmeasured_when_only_passes_were_read() -> None:
    readings = [_qp("d", "PASS", False)]
    measured = measure_quote_provenance(readings)
    assert measured["gate_status"] == "unmeasured"
    assert measured["disqualification_verdicts_without_quoted_wording"] == -1
    assert measured["disqualification_verdicts_without_quoted_wording_evaluated"] == 0
    assert measured["disqualification_verdicts_evaluated"] == 0
    assert measured["readings"] == readings
    assert measured["unmeasured_reason"]
    assert measure_quote_provenance([])["gate_status"] == "unmeasured"


def test_quote_provenance_over_the_real_readings_is_clean() -> None:
    measured = measure_quote_provenance()
    assert measured["gate_status"] == "measured"
    assert measured["disqualification_verdicts_without_quoted_wording"] == 0
    assert measured["disqualification_verdicts_evaluated"] > 0


def test_the_other_unmeasured_shapes_are_minus_one_over_nothing() -> None:
    boundary = eligibility._unmeasured_boundary("why", [{"x": 1}])
    assert boundary == {
        "gate_fields_read_by_the_ranker": -1,
        "ranked_offers_evaluated": 0,
        "gate_status": "unmeasured",
        "unmeasured_reason": "why",
        "results": [{"x": 1}],
    }
    parity = eligibility._unmeasured_language_parity([{"y": 2}])
    assert parity["cross_language_verdict_disagreements"] == -1
    assert parity["cross_language_verdict_disagreements_evaluated"] == 0
    assert parity["gate_status"] == "unmeasured"
    assert parity["unmeasured_reason"]
    assert parity["readings"] == [{"y": 2}]
    shaped = eligibility._unmeasured("because", [])
    assert shaped["unmeasured_reason"] == "because"
    assert shaped["probes_run"] == 0


def _offer(text: str) -> Offer:
    return Offer(id=compute_offer_id(text), source="board", text=text)


def test_filter_eligible_drops_only_a_fail_and_keeps_order_and_all_readings() -> None:
    bar = _offer("Applicants must hold German citizenship at the time of application.")
    quiet = _offer("A role described in plain words with nothing about eligibility at all.")
    candidate = CandidateEligibility(citizenships=("ES",))
    ranked, readings = filter_eligible([bar, quiet], candidate)
    assert [r.verdict for r in readings] == ["FAIL", "PASS"]
    assert ranked == [quiet]
    assert filter_eligible([], candidate) == ([], [])
    flagged = [r for r in filter_eligible([quiet, bar, quiet], candidate)[0]]
    assert flagged == [quiet, quiet]


def test_filter_eligible_keeps_a_flagged_offer() -> None:
    case = next(case for case in PROBES if case.expected == "FLAG")
    offer = _offer(case.text)
    ranked, readings = filter_eligible([offer], case.candidate)
    assert [r.verdict for r in readings] == ["FLAG"]
    assert ranked == [offer]
