"""T34 — the step graph at runtime.

The gate is `unrunnable_step_dispatches == 0`: a dispatcher takes the offered
set at its word, so a step whose non-optional input is missing must never
appear in it. Around that sit the two properties §3.1 says the graph exists for
— what is still owed, and how good what we have is.

The test that matters most is `test_declining_every_offered_step_still_reaches_
a_ranking`. T30 proves the closure over the *declarations*; this proves it over
a real tree, and it is the runtime half of §2.5's promise that any offered step
may be declined without blocking.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from integral.extraction import OfferExtraction
from integral.identity import ProfileStore, create_profile
from integral.lifecycle import (
    collect_offer,
    load_lifecycle_offer,
    save_lifecycle_offer,
    track_new_offer,
    transition,
)
from integral.offers import Offer, connect_manual
from integral.presentation_log import choose, present, record_open_application, rule_out
from integral.process_spec import StepList, load_steps
from integral.profile import EvidenceLog, EvidenceSubject
from integral.profile_standing import standing_for_store
from integral.retraction import retract
from integral.stack_fit import fits_for_store
from integral.step_runtime import (
    DETECTORS,
    REQUIRED_TRACE,
    ProfileView,
    RuntimeError_,
    _produce,
    blocked,
    cycle_gaps,
    is_finished,
    look,
    missing_inputs,
    offered,
    owed,
    present_artefacts,
    probe_runtime,
    runnable,
    sufficiency,
    unknown_artefacts,
    write_evidence,
)


@pytest.fixture
def steps() -> StepList:
    return load_steps()


@pytest.fixture
def store(tmp_path: Path) -> ProfileStore:
    root = tmp_path / "profiles"
    identity = create_profile(root, "Ada Lovelace", language="en")
    return ProfileStore(root, identity.handle)


def _advance(store: ProfileStore, *artefacts: str) -> ProfileView:
    for artefact in artefacts:
        _produce(store, artefact)
    return ProfileView(store)


# --- nothing unrunnable is offered ----------------------------------------


def test_step_without_its_required_inputs_is_never_offered(
    store: ProfileStore, steps: StepList
) -> None:
    view = ProfileView(store)
    present = present_artefacts(view, steps)
    assert "constraints" not in present

    for step in offered(view, steps):
        assert missing_inputs(step, present) == (), f"{step.id} was offered without its inputs"
    assert "sourcing" not in {step.id for step in offered(view, steps)}
    assert "sourcing" in {entry.step for entry in blocked(view, steps)}


def test_a_blocked_step_says_what_it_is_waiting_for(store: ProfileStore, steps: StepList) -> None:
    entry = next(item for item in blocked(ProfileView(store), steps) if item.step == "sourcing")
    assert entry.missing == ("constraints",)
    assert "constraints" in entry.reason()


def test_an_optional_input_does_not_block_a_step(store: ProfileStore, steps: StepList) -> None:
    """§3.1 — an absent optional input makes a step longer, never impossible."""
    view = ProfileView(store)
    present = present_artefacts(view, steps)
    assert "claimed_facts" not in present
    assert "constraints" in {step.id for step in runnable(view, steps)}
    assert "history" in {step.id for step in runnable(view, steps)}


def test_a_finished_step_is_not_offered_again(store: ProfileStore, steps: StepList) -> None:
    """Re-entering a finished step is what the freshness triggers are for."""
    view = _advance(store, "constraints")
    assert "constraints" not in {step.id for step in offered(view, steps)}
    assert "constraints" in {step.id for step in runnable(view, steps)}


# --- the required-only trace ----------------------------------------------


def test_declining_every_offered_step_still_reaches_a_ranking(
    store: ProfileStore, steps: StepList
) -> None:
    """0 → 2 → 7 → 8 → 9, with all eight offered steps declined.

    Nothing optional is ever produced, so if any required step stalls, §2.5's
    promise is false in code however true it is in prose.
    """
    by_id = {step.id: step for step in steps.steps}
    for expected in REQUIRED_TRACE:
        view = ProfileView(store)
        present = present_artefacts(view, steps)
        assert missing_inputs(by_id[expected], present) == (), (
            f"{expected} is blocked with every offered step declined"
        )
        for artefact in by_id[expected].produces:
            _produce(store, artefact)

    assert "rankings" in present_artefacts(ProfileView(store), steps)
    assert not ProfileView(store).has_file("cv", "master.json"), "no offered step ran"


# --- what is owed ----------------------------------------------------------


def test_what_is_owed_names_the_step_that_would_produce_it(
    store: ProfileStore, steps: StepList
) -> None:
    """This is what makes "where were we?" answerable with a step, not a feeling."""
    debts = {entry.artefact: entry.step for entry in owed(ProfileView(store), steps)}
    assert debts["constraints"] == "constraints"
    assert debts["offers"] == "sourcing"
    assert debts["rankings"] == "ranking"
    assert "handle" not in debts, "the handle exists, so it is not owed"


def test_owed_shrinks_as_steps_run(store: ProfileStore, steps: StepList) -> None:
    before = len(owed(ProfileView(store), steps))
    view = _advance(store, "constraints")
    assert len(owed(view, steps)) < before


# --- sufficiency -----------------------------------------------------------


def test_ranking_without_weights_is_l1(store: ProfileStore, steps: StepList) -> None:
    """The level is computed from what exists, not asserted by the caller."""
    view = _advance(store, "constraints", "offers", "extractions", "rankings")
    assert sufficiency(view, steps) == "L1"


def test_l2_needs_both_traits_and_weights(store: ProfileStore, steps: StepList) -> None:
    """One of the two is not the other half.

    A ranking recording L2 on traits alone would be labelled as explaining
    itself in salary-equivalent terms with no salary equivalence to use.
    """
    assert sufficiency(_advance(store, "constraints"), steps) == "L1"
    assert sufficiency(_advance(store, "traits"), steps) == "L1"
    assert sufficiency(_advance(store, "weights"), steps) == "L2"


def test_a_handle_alone_is_l0(store: ProfileStore, steps: StepList) -> None:
    assert sufficiency(ProfileView(store), steps) == "L0"


def test_an_empty_weights_file_is_not_fitted_weights(store: ProfileStore, steps: StepList) -> None:
    """T6 writes it shaped-but-empty at every rebuild, so this matters.

    Treating the placeholder as weights would make every ranking read L2 from
    the first rebuild onward.
    """
    _produce(store, "constraints")
    _produce(store, "traits")
    store.write_json({"part_worths": {}, "reaction_evidence": []}, "profile", "weights.json")
    assert sufficiency(ProfileView(store), steps) == "L1"


def test_unresolved_constraints_are_not_resolved_constraints(
    store: ProfileStore, steps: StepList
) -> None:
    store.write_json({"fields": {}}, "profile", "constraints.json")
    assert sufficiency(ProfileView(store), steps) == "L0"
    store.write_json(
        {"fields": {"salary_floor": {"state": "pending"}}}, "profile", "constraints.json"
    )
    assert sufficiency(ProfileView(store), steps) == "L0"
    store.write_json(
        {"fields": {"salary_floor": {"state": "declined"}}}, "profile", "constraints.json"
    )
    assert sufficiency(ProfileView(store), steps) == "L1"


def test_a_malformed_derived_file_reads_as_absent(store: ProfileStore, steps: StepList) -> None:
    """Reading it as present would offer a step that then cannot run."""
    store.write_text("{not json", "profile", "constraints.json")
    assert sufficiency(ProfileView(store), steps) == "L0"


# --- the table itself ------------------------------------------------------


def test_every_artefact_in_the_graph_has_a_detector(steps: StepList) -> None:
    """Otherwise a newly declared input is absent forever, and its step vanishes."""
    assert unknown_artefacts(steps) == []


def test_no_detector_names_an_artefact_the_graph_does_not(steps: StepList) -> None:
    declared = {artefact for step in steps.steps for artefact in step.produces}
    declared |= {read.artefact for step in steps.steps for read in step.reads}
    assert set(DETECTORS) <= declared | set(steps.external_artefacts)


def test_the_situation_answers_all_three_questions(store: ProfileStore, steps: StepList) -> None:
    situation = look(ProfileView(store), steps)
    assert situation.sufficiency == "L0"
    assert situation.offered
    assert situation.owed
    assert set(situation.offered) <= set(situation.runnable)


# --- the gate --------------------------------------------------------------


def test_the_gate_records_the_measurement_it_made(tmp_path: Path) -> None:
    evidence = tmp_path / "T34.json"
    measured = write_evidence(evidence)
    assert measured["unrunnable_step_dispatches"] == 0
    assert measured["probes_run"] >= 8
    assert json.loads(evidence.read_text(encoding="utf-8")) == measured


def test_the_probe_walks_the_whole_required_trace(tmp_path: Path) -> None:
    """A trace that stops early measures nothing downstream of where it stopped."""
    probes, failures = probe_runtime(tmp_path / "profiles")
    assert failures == []
    assert probes == 1 + 2 * len(REQUIRED_TRACE) + 2


# --- the loop: later cycles, and what a checkpoint accepts -------------------

_LOOP = ("sourcing", "understanding", "ranking", "feedback")


def _t(minute: int) -> str:
    """A moment on one afternoon, so each test reads as a timeline."""
    return f"2026-12-01T{12 + minute // 60:02d}:{minute % 60:02d}:00+00:00"


def _constraint(store: ProfileStore, at: str) -> None:
    _produce(store, "constraints")
    EvidenceLog(store).append(
        recorded_at=at, step="constraints", kind="constraint", text="Girona", source="conversation"
    )


def _advert(title: str, *, source: str = "board_es") -> Offer:
    offer = connect_manual(f"{title} en Girona.", title=title, company="ACME", language="es")
    return offer.model_copy(update={"source": source})


def _fetched(store: ProfileStore, at: str, *, status: int | None = 200, items: int = 1) -> None:
    row: dict[str, Any] = {
        "connector": "board_es",
        "status": status,
        "items": items,
        "at": at,
        "offer_ids": [],
    }
    store.append_jsonl(row, "offers", "_fetches.jsonl")


def _source(store: ProfileStore, title: str, at: str) -> str:
    offer = _advert(title)
    collect_offer(store, offer, at=at)
    _fetched(store, at)
    return offer.id


def _read(store: ProfileStore, offer_id: str) -> None:
    extraction = OfferExtraction(offer_id=offer_id, language="es", unsettled=["on_call_load"])
    store.write_json(extraction.model_dump(mode="json"), "extractions", f"{offer_id}.json")


def _rank(store: ProfileStore, offer_ids: list[str], at: str) -> None:
    revision = EvidenceLog(store).revision().as_json()
    store.write_json(
        {"run_id": at, "pareto": offer_ids, "profile_revision": revision}, "rankings", f"{at}.json"
    )


def _show(store: ProfileStore, offer_ids: list[str], at: str) -> None:
    fits = fits_for_store(store, offer_ids)
    said = standing_for_store(store, fits, offer_ids, language="en")
    present(store, offer_ids, at=at, standing=said)


def _checkpoint(store: ProfileStore, steps: StepList, step_id: str) -> dict[str, Any]:
    """The step's own checkpoint script, run over this profile."""
    step = next(step for step in steps.steps if step.id == step_id)
    folder = f"step-{step.n:02d}-{step_id}"
    skills = Path(__file__).resolve().parents[1] / ".claude" / "skills"
    spec = importlib.util.spec_from_file_location(
        f"_checkpoint_{step_id}", skills / folder / "scripts" / "run_checkpoint.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result: dict[str, Any] = module.checkpoint(store.root, store.handle)
    assert result["coverage_met"] is False or result["cycle_gaps"] == []
    return result


def _met(store: ProfileStore, steps: StepList, step_id: str) -> bool:
    return bool(_checkpoint(store, steps, step_id)["coverage_met"])


def _first_cycle(store: ProfileStore) -> str:
    """Steps 2 and 7-9, done: one advert found, read, ranked at :20 and shown at :21."""
    _constraint(store, _t(0))
    offer_id = _source(store, "Backend", _t(10))
    _read(store, offer_id)
    _rank(store, [offer_id], _t(20))
    _show(store, [offer_id], _t(21))
    return offer_id


def test_every_loop_step_stays_offered_on_the_second_and_third_cycle(
    store: ProfileStore, steps: StepList
) -> None:
    _constraint(store, _t(0))
    for cycle in range(3):
        start = 10 + 60 * cycle
        offer_id = _source(store, f"Backend {cycle}", _t(start))
        _read(store, offer_id)
        _rank(store, [offer_id], _t(start + 10))
        _show(store, [offer_id], _t(start + 11))
        rule_out(store, offer_id, "demasiado lejos", at=_t(start + 12))
        assert set(_LOOP) <= {step.id for step in offered(ProfileView(store), steps)}, cycle


def test_each_loop_step_is_met_by_its_own_work_in_every_cycle(
    store: ProfileStore, steps: StepList
) -> None:
    """The whole loop three times: owed when the cycle opens, met once the step has worked."""
    _constraint(store, _t(0))
    for cycle in range(3):
        start = 10 + 60 * cycle
        assert not _met(store, steps, "sourcing"), cycle
        offer_id = _source(store, f"Backend {cycle}", _t(start))
        assert _met(store, steps, "sourcing"), cycle
        assert not _met(store, steps, "understanding"), cycle
        _read(store, offer_id)
        assert _met(store, steps, "understanding"), cycle
        assert not _met(store, steps, "ranking"), cycle
        _rank(store, [offer_id], _t(start + 10))
        _show(store, [offer_id], _t(start + 11))
        assert _met(store, steps, "ranking"), cycle
        assert not _met(store, steps, "feedback"), cycle
        rule_out(store, offer_id, "demasiado lejos", at=_t(start + 12))
        assert _met(store, steps, "feedback"), cycle


def test_a_step_run_per_offer_is_offered_for_the_next_offer(
    store: ProfileStore, steps: StepList
) -> None:
    """`phases.per_opportunity`: "any number of times" - one CV generated does not end step 11."""
    _first_cycle(store)
    store.write_json({"schema_version": 1}, "cv", "master.json")
    store.write_json({}, "cv", "generated", "o1", "v1", "cv.json")
    assert "application" in {step.id for step in offered(ProfileView(store), steps)}


def test_a_loop_step_is_never_offered_before_its_inputs_exist(
    store: ProfileStore, steps: StepList
) -> None:
    assert not set(_LOOP) & {step.id for step in offered(ProfileView(store), steps)}
    view = _advance(store, "constraints")
    assert set(_LOOP) & {step.id for step in offered(view, steps)} == {"sourcing"}


def test_whether_a_loop_step_is_done_cannot_be_answered_from_presence(steps: StepList) -> None:
    for step in steps.steps:
        if step.phase == "loop":
            with pytest.raises(RuntimeError_):
                is_finished(step, step.produces)


def test_a_loop_step_with_no_completion_check_is_not_done(
    store: ProfileStore, steps: StepList
) -> None:
    known = next(step for step in steps.steps if step.id == "sourcing")
    added = known.model_copy(update={"id": "added_later"})
    assert cycle_gaps(added, ProfileView(store))


# step 7


@pytest.mark.parametrize(("status", "items"), [(403, 0), (None, 0), (200, 0), (503, 4)])
def test_a_fetch_that_brought_nothing_is_not_a_search(
    store: ProfileStore, steps: StepList, status: int | None, items: int
) -> None:
    _first_cycle(store)
    _fetched(store, _t(40), status=status, items=items)
    assert not _met(store, steps, "sourcing")


def test_offer_files_that_hold_no_advert_are_not_sourcing(
    store: ProfileStore, steps: StepList
) -> None:
    _constraint(store, _t(0))
    _fetched(store, _t(10))
    store.write_json({"id": "o1"}, "offers", "o1.json")
    store.append_jsonl({"offer_id": "o2"}, "offers", "notes.jsonl")
    store.path("offers", "empty.json").write_text("", encoding="utf-8")
    assert not _met(store, steps, "sourcing")


def test_adverts_with_no_search_on_record_are_not_sourcing(
    store: ProfileStore, steps: StepList
) -> None:
    _constraint(store, _t(0))
    collect_offer(store, _advert("Backend"), at=_t(10))
    assert not _met(store, steps, "sourcing")


@pytest.mark.parametrize("source", ["web_search", "manual"])
def test_an_advert_found_outside_the_boards_counts_as_this_cycles_search(
    store: ProfileStore, steps: StepList, source: str
) -> None:
    """A market no connector covers is searched on the web: no fetch row is written there."""
    _first_cycle(store)
    collect_offer(store, _advert("Frontend", source=source), at=_t(40))
    assert _met(store, steps, "sourcing")


def test_a_constraint_stated_after_the_search_owes_another_one(
    store: ProfileStore, steps: StepList
) -> None:
    _constraint(store, _t(0))
    _source(store, "Backend", _t(10))
    assert _met(store, steps, "sourcing")
    _constraint(store, _t(11))
    assert not _met(store, steps, "sourcing")
    _fetched(store, _t(12))
    assert _met(store, steps, "sourcing")


def test_a_ranking_nobody_can_date_leaves_the_cycle_open(
    store: ProfileStore, steps: StepList
) -> None:
    _first_cycle(store)
    _fetched(store, _t(40))
    assert _met(store, steps, "sourcing")
    store.write_json({"run_id": "r2", "pareto": ["x"]}, "rankings", "r2.json")
    assert not any(_met(store, steps, step) for step in ("sourcing", "ranking", "feedback"))


# step 8


def test_one_unread_advert_among_read_ones_is_named(store: ProfileStore, steps: StepList) -> None:
    _first_cycle(store)
    unread = _source(store, "Frontend", _t(40))
    result = _checkpoint(store, steps, "understanding")
    assert result["coverage_met"] is False
    assert result["cycle_gaps"] == [f"{unread} has no extraction"]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{}",
        "{not json",
        "[]",
        '{"offer_id": "ID", "scores": [], "unsettled": []}',
        '{"offer_id": "ID", "scores": [], "unsettled": [], "skills": []}',
        '{"offer_id": "another", "unsettled": ["on_call_load"]}',
    ],
)
def test_an_extraction_file_with_no_dimension_reading_is_not_an_extraction(
    store: ProfileStore, steps: StepList, content: str
) -> None:
    _constraint(store, _t(0))
    offer_id = _source(store, "Backend", _t(10))
    _read(store, offer_id)
    assert _met(store, steps, "understanding")
    path = store.path("extractions", f"{offer_id}.json")
    path.write_text(content.replace("ID", offer_id), encoding="utf-8")
    assert not _met(store, steps, "understanding")


def test_extractions_left_over_with_nothing_to_read_are_not_coverage(
    store: ProfileStore, steps: StepList
) -> None:
    offer_id = _first_cycle(store)
    rule_out(store, offer_id, "no", at=_t(22))
    assert not _met(store, steps, "understanding")


# step 9


def test_a_shown_ranking_from_before_the_search_is_stale(
    store: ProfileStore, steps: StepList
) -> None:
    offer_id = _first_cycle(store)
    assert _met(store, steps, "ranking")
    _fetched(store, _t(40))
    assert not _met(store, steps, "ranking")
    _rank(store, [offer_id], _t(41))
    _show(store, [offer_id], _t(42))
    assert _met(store, steps, "ranking")


def test_a_ranking_from_before_the_profile_changed_is_stale(
    store: ProfileStore, steps: StepList
) -> None:
    _first_cycle(store)
    EvidenceLog(store).append(
        recorded_at=_t(30), step="history", kind="episode", text="...", source="conversation"
    )
    assert not _met(store, steps, "ranking")


def test_an_empty_ranking_of_the_current_profile_is_not_a_ranking(
    store: ProfileStore, steps: StepList
) -> None:
    _first_cycle(store)
    _rank(store, [], _t(30))
    assert not _met(store, steps, "ranking")


@pytest.mark.parametrize("content", ["", "{}", '{"pareto": []}'])
def test_a_ranking_that_orders_nothing_is_not_a_ranking(
    store: ProfileStore, steps: StepList, content: str
) -> None:
    _first_cycle(store)
    store.path("rankings", f"{_t(30)}.json").write_text(content, encoding="utf-8")
    assert not _met(store, steps, "ranking")


def test_the_employers_own_copy_does_not_make_the_ranking_stale(
    store: ProfileStore, steps: StepList
) -> None:
    """`canonical_ad` stores it while the ranking is being presented."""
    _first_cycle(store)
    collect_offer(store, _advert("Backend sénior", source="employer:acme.test"), at=_t(21))
    assert _met(store, steps, "ranking")


# step 10


def test_step_10_is_met_after_its_own_re_rank(store: ProfileStore, steps: StepList) -> None:
    """The words come before the ranking they caused; that must not make them stale."""
    offer_id = _first_cycle(store)
    other = _source(store, "Frontend", _t(30))
    _rank(store, [offer_id, other], _t(31))
    _show(store, [offer_id, other], _t(32))
    rule_out(store, offer_id, "otra agencia no", at=_t(33))
    _rank(store, [other], _t(34))
    _show(store, [other], _t(35))
    assert _met(store, steps, "feedback")
    # A further list is a new question, with or without a new search.
    _rank(store, [other], _t(40))
    _show(store, [other], _t(41))
    assert not _met(store, steps, "feedback")


def test_a_choice_made_without_a_reason_is_feedback(store: ProfileStore, steps: StepList) -> None:
    offer_id = _first_cycle(store)
    choose(store, offer_id, at=_t(22))
    assert _met(store, steps, "feedback")


def test_a_remark_about_the_list_is_feedback_until_it_is_taken_back(
    store: ProfileStore, steps: StepList
) -> None:
    _first_cycle(store)
    log = EvidenceLog(store)
    row = log.append(
        recorded_at=_t(22),
        step="feedback",
        kind="reaction",
        text="todas quedan lejos",
        source="conversation",
    )
    assert _met(store, steps, "feedback")
    retract(log, row.id, at=_t(23))
    assert not _met(store, steps, "feedback")


def test_words_from_other_steps_are_not_step_10s(store: ProfileStore, steps: StepList) -> None:
    """On main a step-5 reaction and an interview outcome were enough."""
    offer_id = _first_cycle(store)
    log, about = EvidenceLog(store), EvidenceSubject(kind="offer", id=offer_id)
    log.append(
        recorded_at=_t(22),
        step="reactions",
        kind="reaction",
        text="me gusta",
        source="offer_reaction",
        about=about,
    )
    log.append(
        recorded_at=_t(23),
        step="interview_log",
        kind="outcome",
        text="me llamaron",
        source="interview",
    )
    assert not _met(store, steps, "feedback")


def test_feedback_before_the_list_was_shown_or_about_another_offer_does_not_count(
    store: ProfileStore, steps: StepList
) -> None:
    _constraint(store, _t(0))
    offer_id = _source(store, "Backend", _t(10))
    _rank(store, [offer_id], _t(20))
    EvidenceLog(store).append(
        recorded_at=_t(20), step="feedback", kind="reaction", text="a ver", source="conversation"
    )
    _show(store, [offer_id], _t(21))
    assert not _met(store, steps, "feedback")
    unseen = _advert("Frontend")
    save_lifecycle_offer(store, unseen, track_new_offer(unseen, at=_t(11)))
    rule_out(store, unseen.id, "esta no", at=_t(22))
    record_open_application(store, "Globex", "https://globex.test/jobs", [], at=_t(23))
    assert not _met(store, steps, "feedback")


def test_a_list_from_before_the_search_is_not_the_one_in_front_of_them(
    store: ProfileStore, steps: StepList
) -> None:
    offer_id = _first_cycle(store)
    _fetched(store, _t(40))
    rule_out(store, offer_id, "esta no", at=_t(41))
    assert not _met(store, steps, "feedback")


def test_an_advert_that_closed_after_being_shown_is_not_feedback(
    store: ProfileStore, steps: StepList
) -> None:
    offer_id = _first_cycle(store)
    offer, record = load_lifecycle_offer(store, offer_id)
    save_lifecycle_offer(store, *transition(offer, record, "expired", at=_t(22)))
    assert not _met(store, steps, "feedback")


def test_feedback_is_not_met_while_a_ranking_cannot_be_dated(
    store: ProfileStore, steps: StepList
) -> None:
    offer_id = _first_cycle(store)
    rule_out(store, offer_id, "esta no", at=_t(22))
    store.write_json({"run_id": "r2", "pareto": ["x"]}, "rankings", "r2.json")
    assert cycle_gaps(next(s for s in steps.steps if s.id == "feedback"), ProfileView(store))


def test_the_same_instant_belongs_to_the_earlier_event(
    store: ProfileStore, steps: StepList
) -> None:
    """A tie never opens a cycle: the ranking at :20 used the search at :20."""
    _constraint(store, _t(20))
    offer_id = _source(store, "Backend", _t(20))
    assert _met(store, steps, "sourcing"), "a constraint of the same instant was searched on"
    _show(store, [offer_id], _t(20))
    EvidenceLog(store).append(
        recorded_at=_t(20), step="feedback", kind="reaction", text="a ver", source="conversation"
    )
    assert not _met(store, steps, "feedback")
    _rank(store, [offer_id], _t(20))
    assert not _met(store, steps, "sourcing")


def test_only_adverts_still_to_decide_on_owe_an_extraction(
    store: ProfileStore, steps: StepList
) -> None:
    """A CV sent with no advert has no text, and a copy is read under its original."""
    offer_id = _first_cycle(store)
    record_open_application(store, "Globex", "https://globex.test/jobs", [], at=_t(23))
    copy = _advert("Backend sénior").model_copy(update={"duplicate_of": offer_id})
    save_lifecycle_offer(store, copy, track_new_offer(copy, at=_t(23)))
    assert _met(store, steps, "understanding")
