"""T233 — a ranking that does not order offers names the input that bears on them."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from integral.rank import (
    _FIXTURE_DIMENSIONS,
    _FIXTURE_WEIGHTS,
    ASKS_EMPLOYER,
    DEFAULT_T233_EVIDENCE_PATH,
    MINIMUM_UNSEPARATED_RANKINGS,
    NON_ORDERING_FIELDS,
    Candidate,
    _t233_candidates,
    _t233_cases,
    _t233_rank,
    measure_missing_inputs,
    missing_inputs,
    order_readings,
    point_band,
    t233_discrepancies,
    unseparated_units,
)

CASES = _t233_cases()
RANKS = [_t233_rank(c) for c in CASES]
(
    IDENTICAL,
    L1_TIED,
    L1_NO_SALARY,
    UNKNOWN_PRICED,
    L2_NO_SALARY,
    BARE,
    TRAIT,
    SILENT_AXIS_L2,
    SILENT_AXIS_L1,
    AXIS_BUT_NO_SALARY,
    TRAIT_UNSCORED,
    GENUINE_TIE,
    FIT_ONLY,
    L1_TWO_CAUSES,
    L1_TWO_CAUSES_ONE_SILENT,
    L2_TWO_CAUSES,
    L2_TWO_UNKNOWNS,
) = range(17)


def entries(index: int) -> list[dict[str, Any]]:
    return missing_inputs(RANKS[index], _t233_candidates(CASES[index]))


def names(index: int) -> list[str]:
    return [e["input"] for e in entries(index)]


def test_every_case_leaves_offers_unseparated() -> None:
    assert all(unseparated_units(r) for r in RANKS)
    assert len(RANKS) == MINIMUM_UNSEPARATED_RANKINGS


# --- F1: every field that says "not ordered" is read -----------------------------------------


def test_the_listed_fields_are_exactly_the_non_ordering_fields_order_readings_publishes() -> None:
    published = set(order_readings([], {}))
    assert published - {"order_basis"} == set(NON_ORDERING_FIELDS)


@pytest.mark.parametrize(
    ("field", "index"),
    [("ties", IDENTICAL), ("incomparable", UNKNOWN_PRICED), ("unordered", L1_NO_SALARY)],
)
def test_blanking_any_non_ordering_field_changes_what_is_unseparated(
    field: str, index: int
) -> None:
    ranking = RANKS[index]
    assert ranking[field], "the example must publish this field"
    assert unseparated_units({**ranking, field: []}) < unseparated_units(ranking)


def test_an_unknown_priced_dimension_is_named_on_the_incomparable_pair() -> None:
    assert not RANKS[UNKNOWN_PRICED]["ties"]
    assert RANKS[UNKNOWN_PRICED]["incomparable"]
    assert names(UNKNOWN_PRICED) == ["unknown:remote"]


def test_an_unpublished_salary_on_an_incomparable_pair_is_named() -> None:
    assert RANKS[L2_NO_SALARY]["incomparable"]
    assert names(L2_NO_SALARY) == ["salary"]


# --- F5: the salary path, and whose answer it is ---------------------------------------------


def test_salary_is_named_for_the_offer_without_one_and_is_the_employers_to_give() -> None:
    assert RANKS[L1_NO_SALARY]["unordered"]
    [entry] = entries(L1_NO_SALARY)
    assert entry["input"] == "salary"
    assert entry["asked_of"] == "employer"
    assert entry["answer_would"] == ASKS_EMPLOYER


def test_a_candidate_input_is_asked_of_the_candidate() -> None:
    [entry] = entries(L1_TIED)
    assert (entry["input"], entry["offers"], entry["asked_of"]) == ("weights", 2, "candidate")


# --- F2: an input is named only if it bears on an unseparated offer --------------------------


def test_identical_offers_are_unseparated_and_nothing_would_separate_them() -> None:
    assert unseparated_units(RANKS[IDENTICAL])
    assert entries(IDENTICAL) == []


def test_a_trait_no_offer_scores_is_not_named() -> None:
    assert RANKS[TRAIT_UNSCORED]["unpriced_trait_dimensions"]["dimensions"] == ["company_kind"]
    assert entries(TRAIT_UNSCORED) == []


def test_a_trait_that_is_not_a_ranked_dimension_is_not_named() -> None:
    case = {k: v for k, v in CASES[TRAIT].items() if k != "extra_dimensions"}
    candidates = [
        replace(c, scores={k: v for k, v in c.scores.items() if k in _FIXTURE_DIMENSIONS})
        for c in CASES[TRAIT]["candidates"]
    ]
    case["candidates"] = candidates
    ranking = _t233_rank(case)
    assert "company_kind" in ranking["unpriced_trait_dimensions"]["dimensions"]
    assert "company_kind" not in ranking["dimensions"]
    assert missing_inputs(ranking, _t233_candidates(case)) == []


def test_a_real_tie_with_everything_priced_and_known_reports_nothing_missing() -> None:
    assert unseparated_units(RANKS[GENUINE_TIE])
    assert entries(GENUINE_TIE) == []


def test_an_axis_read_from_the_cv_is_never_asked_of_the_candidate() -> None:
    assert entries(FIT_ONLY) == []


def test_a_ranked_dimension_nothing_prices_is_a_preference_and_a_said_one_a_weight() -> None:
    assert names(BARE) == ["preference:company_kind"]
    assert names(TRAIT) == ["weight:company_kind"]


# --- F6: the gate measures both directions ---------------------------------------------------


def test_the_measure_is_clean_and_each_direction_can_rise() -> None:
    measured = measure_missing_inputs()
    assert measured["rankings_with_unordered_ties_and_no_named_missing_input"] == 0
    assert measured["inputs_named_that_bear_on_no_unseparated_offer"] == 0
    assert measured["nothing_missing_controls"] == 4
    assert measured["silent_when_reporter_is_empty"] == 13
    assert measured["spurious_when_reporter_always_names_weights"] > 0
    assert measured["unseparated_rankings"] == len(CASES)


def test_a_reporter_reduced_to_one_fallback_is_caught_in_both_directions() -> None:
    found = t233_discrepancies(CASES, lambda _r, _c: [{"input": "preferences"}])
    assert found["silent"] > 0
    assert found["spurious"] > 0


def test_committed_evidence_matches_the_measure() -> None:
    committed = json.loads(Path(DEFAULT_T233_EVIDENCE_PATH).read_text(encoding="utf-8"))
    assert committed == measure_missing_inputs()


# --- F7: the instruction itself is pinned, not a keyword -------------------------------------

ROOT = Path(__file__).resolve().parents[1]
TEXTS = {
    "step-07": ROOT / ".claude/skills/step-07-sourcing/SKILL.md",
    "step-09": ROOT / ".claude/skills/step-09-ranking/SKILL.md",
    "spec": ROOT / "status/spec-v2-steps.md",
}
#: The passage each file gives to the T233 instruction: from its start marker to its end marker.
REGION = {
    "step-07": ('```text\n"Fourteen new', "Writes `last_activity`."),
    "step-09": ("## Say what the order could not use (T233)", "## Say what is working"),
    "spec": ('**Boundary.** *"Fourteen new', "**Gate.** `offer_schema"),
}
RULE = {
    "step-07": "never ask whether they want it ranked",
    "step-09": "never ask whether to rank before showing the list",
    "spec": "The ranked view follows at once, with no question first",
}
ASKING_WHETHER = re.compile(
    r"\b(ask|asks|asking|want|wants|shall|should)\b[^.?!]*\b(whether|if|before)\b", re.I
)


def instruction_defects(name: str, text: str) -> list[str]:
    """The rule sentence must be present, and no sentence may ask before ranking."""
    start, end = REGION[name]
    if start not in text or end not in text:
        return [f"{name}: the T233 passage is missing"]
    flat = " ".join(text[text.index(start) : text.index(end, text.index(start))].split())
    defects = [] if RULE[name] in flat else [f"{name}: the rule sentence is missing"]
    for sentence in re.split(r"(?<=[.?!])\s+", flat):
        # Only the rule sentence itself may mention asking; a "not" in any other sentence
        # does not exempt it, so a contradiction appended after the rule is still refused.
        if ASKING_WHETHER.search(sentence) and RULE[name] not in sentence:
            defects.append(f"{name}: asks before ranking: {sentence[:80]}")
        if "Want to see them" in sentence:
            defects.append(f"{name}: the old question is back")
    return defects


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_the_instruction_is_present_and_no_ask_before_ranking_wording_remains(name: str) -> None:
    assert instruction_defects(name, TEXTS[name].read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_the_check_refuses_an_inverted_instruction(name: str) -> None:
    inverted = "Ask the candidate whether they want the list ranked before showing it."
    assert instruction_defects(name, inverted)
    assert instruction_defects(name, "Want to see them?")


def test_a_bare_ask_before_showing_the_list_is_refused() -> None:
    for name in sorted(TEXTS):
        end = REGION[name][1]
        text = TEXTS[name].read_text(encoding="utf-8")
        broken = text.replace(end, "Ask the candidate before showing the ranked list.\n" + end, 1)
        assert instruction_defects(name, broken), name


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_a_contradiction_appended_after_the_rule_is_refused(name: str) -> None:
    text = TEXTS[name].read_text(encoding="utf-8")
    end = REGION[name][1]
    # one with no "rank" in it, one with a "not" in it: neither may hide behind the rule sentence
    for extra in (
        "Ask the candidate whether they would like it first.",
        "Do not skip asking if they want it.",
    ):
        broken = text.replace(end, extra + "\n" + end, 1)
        assert instruction_defects(name, broken), extra


def test_step_9_never_asks_the_candidate_for_the_adverts_silence() -> None:
    text = " ".join(TEXTS["step-09"].read_text(encoding="utf-8").split())
    assert "never ask the candidate for it" in text
    assert "does not publish it" in text


def test_the_step_9_section_caps_what_is_said_and_does_not_claim_a_separation() -> None:
    text = " ".join(TEXTS["step-09"].read_text(encoding="utf-8").split())
    assert "no more than two" in text
    assert "never" in text and "would separate" in text
    assert "are not currently separated" in text


def test_the_step_7_close_puts_the_list_before_the_question() -> None:
    text = TEXTS["step-07"].read_text(encoding="utf-8")
    assert text.index("[the ranked list follows]") < text.index("Want to?")


def test_the_spec_quotes_the_closing_line_with_the_list_marker_before_the_question() -> None:
    start, end = REGION["spec"]
    text = TEXTS["spec"].read_text(encoding="utf-8")
    text = " ".join(text[text.index(start) : text.index(end)].split())
    assert text.index("[the ranked list follows]") < text.index("Want to?")


def test_the_step_8_standalone_close_hands_to_the_ranking_without_a_question() -> None:
    for path in (ROOT / ".claude/skills/step-08-understanding/SKILL.md", TEXTS["spec"]):
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert "I'm going straight to the ranking" in text, path
        assert 'Here it is."*' in text or 'Here it is."' in text, path
        assert "I'd go straight to the ranking" not in text, path


# --- B1: a candidate-priced input is named only when pricing it can separate the unit ----------


def test_an_advert_silent_on_an_axis_is_the_adverts_and_not_a_preference() -> None:
    [entry] = entries(SILENT_AXIS_L2)
    assert (entry["input"], entry["asked_of"], entry["answer_would"]) == (
        "unknown:company_kind",
        "employer",
        ASKS_EMPLOYER,
    )
    [entry] = entries(SILENT_AXIS_L1)
    assert (entry["input"], entry["asked_of"]) == ("unknown:remote", "employer")


def test_a_unit_missing_a_salary_names_the_salary_and_no_candidate_input() -> None:
    assert names(AXIS_BUT_NO_SALARY) == ["salary"]


def test_weights_do_not_count_an_offer_with_no_salary() -> None:
    a, b, c = (
        replace(x, salary_per_month=y, pay=point_band(y, "EUR"))
        for x, y in zip(CASES[L1_NO_SALARY]["candidates"], (3000.0, 3000.0, None), strict=True)
    )
    b = replace(b, scores={**b.scores, "remote": 1.0, "commute": 0.0})
    case = {**CASES[L1_NO_SALARY], "candidates": [a, b, c]}
    ranking = _t233_rank(case)
    by_name = {e["input"]: e for e in missing_inputs(ranking, _t233_candidates(case))}
    assert by_name["salary"]["offers"] == 3
    assert by_name["weights"]["offers"] == 2


def _axis_case(level: str, silence: str, salary: str) -> dict[str, Any]:
    """One 2-offer ranking: an axis scored by all / silent on one / silent on all, a salary on
    all / missing on one, under L1 (no weights) or L2 (fixed weights)."""
    l1 = level == "L1"
    axis = "remote" if l1 else "company_kind"
    base = {"remote": 0.5, "commute": 0.5, "mentoring": 0.5}
    base_b = (
        {"remote": 0.5, "commute": 0.5, "mentoring": 0.5}
        if l1
        else {"remote": 0.75, "commute": -0.25, "mentoring": 0.5}
    )
    a = {**base, axis: 0.5 if l1 else 1.0}
    b = {**base_b, axis: 1.0 if l1 else -1.0}
    if silence in ("one", "all"):
        b.pop(axis)
    if silence == "all":
        a.pop(axis)
    cands = [
        Candidate(
            offer_id=f"sha256:{n * 64}",
            salary_per_month=None if (salary == "missing" and n == "b") else 3000.0,
            scores=sc,
            unknown=frozenset(_FIXTURE_DIMENSIONS) - set(sc),
            pay=point_band(None if (salary == "missing" and n == "b") else 3000.0, "EUR"),
        )
        for n, sc in (("a", a), ("b", b))
    ]
    return {
        "candidates": cands,
        "weights": None if l1 else _FIXTURE_WEIGHTS,
        "extra_dimensions": () if l1 else ("company_kind",),
    }


@pytest.mark.parametrize("level", ["L1", "L2"])
@pytest.mark.parametrize("salary", ["all", "missing"])
@pytest.mark.parametrize("silence", ["none", "one", "all"])
def test_the_reporter_agrees_with_the_counterfactual_over_the_whole_axis(
    level: str, silence: str, salary: str
) -> None:
    case = _axis_case(level, silence, salary)
    found = t233_discrepancies([case])
    assert (found["silent"], found["spurious"]) == (0, 0), (level, silence, salary)


def test_the_step_7_close_caps_what_is_said_and_does_not_claim_a_separation() -> None:
    start, end = REGION["step-07"]
    text = TEXTS["step-07"].read_text(encoding="utf-8")
    text = " ".join(text[text.index(start) : text.index(end)].split())
    assert "at most the one or two entries with the most `offers`" in text
    assert "would separate" not in text


@pytest.mark.parametrize(
    "index", [L1_TWO_CAUSES, L1_TWO_CAUSES_ONE_SILENT, L2_TWO_CAUSES, L2_TWO_UNKNOWNS]
)
def test_a_unit_with_two_causes_is_not_spurious(index: int) -> None:
    """Each named input helps only together with another; the claim is still true (#791)."""
    assert names(index)
    found = t233_discrepancies([CASES[index]])
    assert (found["silent"], found["spurious"]) == (0, 0), names(index)


def test_l1_names_weights_when_the_salaries_differ_and_nothing_ties() -> None:
    """No weights is said for any L1 ranking whose offers differ on a ranked axis (#791)."""
    a, b = CASES[L1_TIED]["candidates"]
    case = {
        **CASES[L1_TIED],
        "candidates": [a, replace(b, salary_per_month=3500.0, pay=point_band(3500.0, "EUR"))],
    }
    ranking = _t233_rank(case)
    assert not unseparated_units(ranking)
    assert [e["input"] for e in missing_inputs(ranking, _t233_candidates(case))] == ["weights"]
