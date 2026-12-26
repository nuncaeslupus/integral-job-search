"""Step 9 as one command (#1142): it must say what its calls say when made one by one."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from integral import stated_pricing
from integral.constraints_step import CandidateTurn, resolve
from integral.cv_store import CVMaster, write_master
from integral.dimensions import ad_side, load_dimensions
from integral.employer_brief import record_brief
from integral.explain import explain
from integral.extraction import OfferExtraction, extract
from integral.fit import fit_candidates
from integral.identity import ProfileStore, create_profile
from integral.lifecycle import (
    load_lifecycle_offer,
    save_lifecycle_offer,
    track_new_offer,
    transition,
)
from integral.offers import Location, Offer, Salary, connect_manual
from integral.pay_normalise import DatedRate, RateTable, annotate, candidate_for
from integral.presentation import page_ids, render
from integral.presentation_log import partition, present, shown_notes, withheld_line
from integral.profile import EvidenceLog
from integral.profile_standing import standing_for_store
from integral.rank import FIT_DIMENSIONS, rank, rankable_dimensions, weights_for_currency
from integral.ranking_run import build_page, keep, main, run
from integral.recurring_adverts import record_sighting
from integral.sourcing_exclusions import Exclusion, record_exclusion
from integral.stack_fit import fits_for_store
from integral.stated_pricing import pricing_inputs, record_stated_price

AT = "2026-10-01T09:00:00+00:00"
RATE = DatedRate("USD", 0.9, "2026-10-01", "a rate passed in")
ROOT = Path(__file__).resolve().parents[1]

#: (title, employer, text, pay)
ADVERTS: tuple[tuple[str, str, str, Salary | None], ...] = (
    (
        "Senior Python Developer",
        "Acme",
        "Fully remote. Python and Kubernetes. On-call rotation every month. Fluent English.",
        Salary(min=42000, max=48000, currency="EUR", period="year", stated=True),
    ),
    (
        "Backend Engineer",
        "Borealis",
        "On-site in Girona, no on-call. Python and Go.",
        Salary(min=3400, max=3400, currency="EUR", period="month", stated=True),
    ),
    (
        "Data Engineer",
        "Cobalt",
        "Hybrid, two days at the office. SQL.",
        Salary(min=60000, max=70000, currency="USD", period="year", stated=True),
    ),
    ("Platform Engineer", "Dune", "Remote work. Terraform and AWS. Mentoring programme.", None),
    (
        "Junior Tester",
        "Ember",
        "On-site. Daily commute required.",
        Salary(min=20000, max=20000, currency="EUR", period="year", stated=True),
    ),
)


def _profile(
    root: Path, *, language: str = "en", salary: CandidateTurn | None = None
) -> ProfileStore:
    identity = create_profile(root, "Ada", handle="ada", language=language)  # type: ignore[arg-type]
    store = ProfileStore(root, identity.handle)
    stated = CandidateTurn("salary", "state", {"floor": 30000, "currency": "EUR"}, "not under 30k")
    resolve(store, [salary or stated], now=AT)
    return store


def _advert(
    store: ProfileStore,
    title: str,
    company: str,
    text: str,
    pay: Salary | None,
    url: str | None = None,
) -> Offer:
    offer = connect_manual(
        f"{title}. {text}",
        title=title,
        company=company,
        language="en",
        url=url or f"https://jobs.example/{company.lower()}",
        location=Location(raw="Spain"),
        salary=pay,
    )
    save_lifecycle_offer(store, offer, track_new_offer(offer, at=AT))
    return offer


def _read(store: ProfileStore, offer: Offer) -> None:
    read = extract(offer, load_dimensions())
    store.write_json(read.model_dump(mode="json"), "extractions", f"{offer.id}.json")


def _brief(store: ProfileStore, offer_id: str, **changes: Any) -> None:
    fields: dict[str, Any] = {
        "real_employer": "The employer",
        "resolved_via": "apply_link",
        "source_posting_url": "https://employer.example/job",
        "live_at_source": "true",
        "checked_at": AT,
        "what_they_do": "software",
        "sector": "software",
        "pay": "not published",
        "hires_in_candidate_country": "true",
    }
    record_brief(store, offer_id, **{**fields, **changes})


@pytest.fixture
def store(tmp_path: Path) -> ProfileStore:
    """Weights fitted from choices, a stated price, a CV, five live adverts read by step 8."""
    store = _profile(tmp_path)
    stated_pricing._choices(store, "EUR")
    record_stated_price(
        store,
        dimension="on_call_load",
        direction="less",
        strength="strong",
        currency="EUR",
        text="on-call wears me out",
        at=AT,
    )
    master = {
        "skills": [{"name": "Python", "level": "strong"}, {"name": "Kubernetes", "level": "basic"}],
        "languages": [{"language": "en", "level": "conversational"}],
    }
    write_master(store, CVMaster.model_validate(master))
    for advert in ADVERTS:
        _read(store, _advert(store, *advert))
    return store


def _id(store: ProfileStore, company: str) -> str:
    offers = [json.loads(p.read_text()) for p in store.path("offers").glob("*.json")]
    return str(next(o["id"] for o in offers if o["company"] == company))


def _by_hand(store: ProfileStore, offer_ids: list[str]) -> tuple[dict[str, Any], str, list[str]]:
    """The calls the step-9 skill listed one by one before the command, in its order."""
    traits, weights = pricing_inputs(store)
    currency = "EUR"
    table = RateTable(currency, (RATE,))
    dims = rankable_dimensions([d.id for d in ad_side(load_dimensions())], weights, currency)
    candidates, readings = [], []
    offers = [load_lifecycle_offer(store, i)[0] for i in offer_ids]
    for offer in offers:
        raw = store.read_json("extractions", f"{offer.id}.json")
        candidate, reading = candidate_for(
            offer, OfferExtraction.model_validate(raw), dimensions=dims, table=table
        )
        candidates.append(candidate)
        readings.append(reading)
    candidates = fit_candidates(store, candidates)
    ranking = annotate(
        rank(
            candidates,
            dimensions=[*dims, *FIT_DIMENSIONS],
            revision=EvidenceLog(store).revision(),
            weights=weights,
            at=AT,
            currency=table.target,
            stack=fits_for_store(store, offer_ids),
            traits=traits,
        ),
        readings,
        table,
    )
    explanations = explain(ranking, candidates, weights_for_currency(weights, currency))
    show, _ = partition(store, page_ids(ranking, 5, 0))
    page = render(ranking, offers, explanations=explanations, language="en")
    return ranking, page, show


def test_the_command_ranks_exactly_as_its_calls_made_by_hand(store: ProfileStore) -> None:
    ids = [_id(store, company) for _, company, _, _ in ADVERTS]
    ranking, text, show = _by_hand(store, ids)
    result = run(store, at=AT, rates=[RATE])
    page = build_page(store, result)
    assert result.ranking == ranking
    assert page.text == text
    assert page.show == show
    assert page.notes == shown_notes(store, show)
    assert page.standing == standing_for_store(store, result.stack, show, language="en")
    # The fixture reaches what the calls differ on: every source of a price, a fit, a rate.
    assert ranking["level"] == "L2" and ranking["priced_by"]["stated"] == ["on_call_load"]
    assert ranking["priced_by"]["fitted"]
    assert ranking["unpriced_trait_dimensions"]["checked"]
    assert ranking["pay"][_id(store, "Cobalt")]["converted_from"] == "USD"
    assert ranking["unpaid_offers"] == [_id(store, "Dune")]
    assert set(FIT_DIMENSIONS) <= set(ranking["dimensions"])


def _rankings(store: ProfileStore) -> list[Path]:
    directory = store.path("rankings")
    return sorted(directory.glob("*.json")) if directory.is_dir() else []


def _command(store: ProfileStore, *extra: str) -> int:
    root = str(store.path().parent)
    rate = ["--rate", "USD", "0.9", "2026-10-01", "a rate passed in"]
    return main(["--root", root, "--handle", store.handle, *rate, *extra])


def test_the_command_stores_the_ranking_and_prints_the_list(
    store: ProfileStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _command(store) == 0
    out = capsys.readouterr().out
    (path,) = _rankings(store)
    stored = json.loads(path.read_text())
    page = build_page(store, run(store, at=AT, rates=[RATE]))
    assert page.text in out and stored["pareto"] and all(i in out for i in page.show)
    assert page.standing.strengths in out and page.standing.widen in out
    assert "no published pay" in out
    assert not store.exists("search", "presentations.jsonl")


def test_a_preview_leaves_no_ranking_and_no_row(store: ProfileStore) -> None:
    assert _command(store, "--preview") == 0
    assert _rankings(store) == [] and not store.exists("search", "presentations.jsonl")


def test_only_offers_a_brief_clears_are_shown_and_recorded(
    store: ProfileStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _command(store, "--present") == 1  # nothing briefed: nothing shown, nothing stored
    assert _rankings(store) == [] and not store.exists("search", "presentations.jsonl")
    cleared, abroad = _id(store, "Acme"), _id(store, "Borealis")
    _brief(store, cleared)
    _brief(store, abroad, hires_in_candidate_country="false")
    capsys.readouterr()
    assert _command(store, "--present", "--phrase", "the first list") == 0
    out = capsys.readouterr().out
    (row,) = store.read_jsonl("search", "presentations.jsonl")
    assert row["offer_ids"] == [cleared] and row["phrase"] == "the first list"
    page, rest = out.split("== Offers on the list", 1)
    assert "https://jobs.example/acme" in page and "https://jobs.example/borealis" not in page
    assert abroad in rest.split("== No employer brief clears these ==", 1)[1]
    # The checkpoint recomputes the lines in the profile's own language.
    script = ROOT / ".claude/skills/step-09-ranking/scripts/run_checkpoint.py"
    spec = importlib.util.spec_from_file_location("_ranking_checkpoint", script)
    assert spec and spec.loader
    checkpoint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checkpoint)
    result = checkpoint.checkpoint(store.path().parent, store.handle)
    assert result["unstated_standing"] == [] and result["unpresented_ranking"] == []
    assert result["cycle_gaps"] == [] and result["coverage_met"] is True


def test_an_offer_the_candidate_ruled_on_gets_no_card(store: ProfileStore) -> None:
    applied = _id(store, "Acme")
    twin = _advert(store, "Senior Python Developer", "Acme", "The same job, reworded.", None)
    _read(store, twin)
    offer, record = load_lifecycle_offer(store, applied)
    for status in ("shortlisted", "applied"):
        offer, record = transition(offer, record, status, at=AT)
    save_lifecycle_offer(store, offer, record)
    result = run(store, at=AT, rates=[RATE])
    page = build_page(store, result, limit=10)
    assert applied not in result.offers  # no longer live
    assert twin.id in result.ranking["pareto"] and twin.id not in page.show
    assert [held.offer_id for held in page.held] == [twin.id]
    assert "Senior Python Developer" not in page.text


def test_the_employers_own_copy_is_ranked_and_a_recurring_advert_is_marked(
    store: ProfileStore,
) -> None:
    copy = _id(store, "Dune")
    own = _advert(store, "Platform Engineer", "Dune", "Remote work. Terraform.", ADVERTS[0][3])
    _read(store, own)
    store.write_json(
        {"outcome": "canonical", "canonical_offer_id": own.id},
        "offers",
        "canonical",
        f"{copy}.json",
    )
    for month in ("2026-06-01", "2026-07-01", "2026-08-01"):
        record_sighting(store, own, month)
    result = run(store, at=AT, rates=[RATE])
    assert copy not in result.offers and own.id in result.ranking["pareto"]
    assert "2026-06" in build_page(store, result, limit=10).text


def test_the_next_group_keeps_the_ranking_on_screen(store: ProfileStore) -> None:
    for _, company, _, _ in ADVERTS:
        _brief(store, _id(store, company))
    assert _command(store, "--present", "--limit", "2") == 0
    assert _command(store, "--present", "--limit", "2", "--offset", "1") == 0
    assert len(_rankings(store)) == 1
    assert len(list(store.read_jsonl("search", "presentations.jsonl"))) == 2
    EvidenceLog(store).append(
        recorded_at=AT,
        step="feedback",
        kind="statement",
        text="more like this",
        source="conversation",
    )
    assert _command(store, "--present", "--limit", "2") == 0  # the profile moved: a new ranking
    assert len(_rankings(store)) == 2


def test_a_ranking_that_differs_is_stored_beside_the_first(store: ProfileStore) -> None:
    ranking = run(store, at=AT, rates=[RATE]).ranking
    assert keep(store, ranking) == AT
    later = {**ranking, "run_id": "2026-10-02T09:00:00+00:00"}
    assert keep(store, later) == AT
    assert keep(store, {**later, "pareto": later["pareto"][:1]}) == later["run_id"]


def test_pay_with_no_rate_is_refused_by_name_and_the_rest_ranked(
    store: ProfileStore, capsys: pytest.CaptureFixture[str]
) -> None:
    result = run(store, at=AT)
    refused = _id(store, "Cobalt")
    assert list(result.refused) == [refused]
    ranking = result.ranking
    assert refused not in [*ranking["pareto"], *ranking["dominated"]]
    assert len(ranking["pareto"]) + len(ranking["dominated"]) == len(ADVERTS) - 1
    main(["--root", str(store.path().parent), "--handle", store.handle])
    assert f"not ranked: Data Engineer, Cobalt ({refused})" in capsys.readouterr().out


def test_with_no_currency_known_pay_is_compared_only_in_one(tmp_path: Path) -> None:
    store = _profile(tmp_path, salary=CandidateTurn("salary", "decline"))
    pounds = Salary(min=50000, max=50000, currency="GBP", period="year", stated=True)
    for company in ("Acme", "Borealis"):
        _read(store, _advert(store, "Engineer", company, f"Work at {company}.", pounds))
    ranking = run(store, at=AT).ranking
    assert ranking["currency"] is None and len(ranking["pay"]) == 2
    _read(store, _advert(store, "Engineer", "Cobalt", "Work.", ADVERTS[0][3]))
    assert main(["--root", str(tmp_path), "--handle", "ada"]) == 1


def test_the_list_is_in_the_profiles_language(tmp_path: Path) -> None:
    store = _profile(tmp_path, language="es")
    _read(store, _advert(store, *ADVERTS[0]))
    page = build_page(store, run(store, at=AT))
    assert page.text.startswith("Provisional: he puesto") and page.standing.language == "es"


def test_an_unknown_handle_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _profile(tmp_path)
    assert main(["--root", str(tmp_path), "--handle", "nobody"]) == 2
    assert "no such profile 'nobody'" in capsys.readouterr().err
    assert not (tmp_path / "nobody").exists()


def test_a_missing_input_names_the_step_that_makes_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bare = create_profile(tmp_path, "Bare", handle="bare")
    assert main(["--root", str(tmp_path), "--handle", bare.handle]) == 1
    said = capsys.readouterr().err
    assert "step 2 (constraints)" in said and "step 7 (sourcing)" in said
    store = _profile(tmp_path)
    offer = _advert(store, *ADVERTS[0])
    # A file that holds only the skill pass is not a reading of the advert's dimensions.
    unread = OfferExtraction(offer_id=offer.id, language="en", skills=[])
    for payload in (None, unread.model_dump(), {"offer_id": offer.id, "scores": ["?"]}):
        if payload is not None:
            store.write_json(payload, "extractions", f"{offer.id}.json")
        assert main(["--root", str(tmp_path), "--handle", "ada"]) == 1
        said = capsys.readouterr().err
        assert "step 8 (understanding)" in said and offer.id in said
    assert _rankings(store) == []


@pytest.mark.parametrize(
    "extra", [["--offset", "9"], ["--rate", "USD", "x", "2026-10-01", "s"], ["--limit", "0"]]
)
def test_an_argument_that_cannot_be_used_exits_2(store: ProfileStore, extra: list[str]) -> None:
    root = str(store.path().parent)
    try:
        code = main(["--root", root, "--handle", store.handle, *extra])
    except SystemExit as stop:
        code = stop.code  # type: ignore[assignment]
    assert code == 2 and _rankings(store) == []


def test_repeats_are_said_after_the_unbriefed_are_left_out(store: ProfileStore) -> None:
    shown = _id(store, "Acme")
    _brief(store, shown)
    present(store, [shown], at=AT)
    page = build_page(store, run(store, at=AT, rates=[RATE]), cleared_only=True)
    assert page.show == [shown]
    assert any("ya se te habían mostrado" in note for note in page.notes)


def test_a_copy_of_an_unbriefed_offer_is_not_withheld_as_a_repeat(store: ProfileStore) -> None:
    for _, company, _, _ in ADVERTS[1:]:
        _brief(store, _id(store, company))
    first = _id(store, "Acme")
    twin = _advert(store, "Senior Python Developer", "Acme", "The same job, reworded.", None)
    _read(store, twin)
    result = run(store, at=AT, rates=[RATE])
    listed = page_ids(result.ranking, 10, 0)
    one, other = sorted((first, twin.id), key=listed.index)
    _brief(store, other)
    page = build_page(store, result, limit=10, cleared_only=True)
    assert other in page.show and one in page.unbriefed
    assert not page.held


def test_the_skill_runs_the_command() -> None:
    text = (ROOT / ".claude/skills/step-09-ranking/SKILL.md").read_text(encoding="utf-8")
    assert "python -m integral.ranking_run --handle <handle> --preview" in text
    assert "python -m integral.ranking_run --handle <handle> --present" in text


def _applied(store: ProfileStore, offer_id: str) -> None:
    offer, record = load_lifecycle_offer(store, offer_id)
    for status in ("shortlisted", "applied"):
        offer, record = transition(offer, record, status, at=AT)
    save_lifecycle_offer(store, offer, record)


def _to_be_said(out: str) -> list[str]:
    section = out.split("== Say with the list ==\n", 1)[1]
    return section.split("\n\n== Say after the cards ==", 1)[0].splitlines()


def test_every_line_to_say_with_the_list_is_printed(
    store: ProfileStore, capsys: pytest.CaptureFixture[str]
) -> None:
    # A withheld copy, an earlier application to a near title, an advert with no employer,
    # a skill exclusion step 8 has not read, and pay with no rate.
    live, tester = _id(store, "Acme"), _id(store, "Ember")
    near = _advert(
        store,
        "Senior Python Developer (Payments)",
        "Acme",
        "Payments work.",
        None,
        url="https://jobs.example/acme-payments",
    )
    _applied(store, near.id)
    twin = _advert(store, "Junior Tester", "Ember", "The same job, reworded.", None)
    _read(store, twin)
    _applied(store, tester)
    _read(store, _advert(store, "Analyst", "", "Reports and spreadsheets.", None))
    record_exclusion(
        store,
        Exclusion(about="skill:go", stated_at_cycle=1, words="No Go.", terms=("golang",)),
    )
    EvidenceLog(store).append(
        recorded_at=AT,
        step="history",
        kind="statement",
        text="I liked mentoring",
        source="conversation",
        dimensions=("mentoring",),
    )
    assert main(["--root", str(store.path().parent), "--handle", store.handle, "--limit", "9"]) == 0
    said = _to_be_said(capsys.readouterr().out)
    result = run(store, at=AT)
    page = build_page(store, result, limit=9)
    assert live in page.show and page.held and len(page.notes) >= 2
    assert withheld_line(page.held) in said
    assert all(note in said for note in page.notes)
    assert any(line.startswith(f"PRIOR {live}: ") for line in said)
    assert any(line.startswith("pay of Senior Python Developer, Acme: ") for line in said)
    assert any(line.startswith("not ranked: Data Engineer, Cobalt ") for line in said)
    assert any(line.startswith("said but not priced: ") for line in said)
    assert "priced by a statement: on_call_load" in said
    assert any(line.startswith('missing input: {"input": ') for line in said)


def test_a_ranking_with_no_total_is_said_to_have_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _profile(tmp_path)
    record_stated_price(
        store,
        dimension="on_call_load",
        direction="less",
        strength="strong",
        currency="EUR",
        text="on-call wears me out",
        at=AT,
    )
    for company in ("Acme", "Borealis"):
        _read(store, _advert(store, "Clerk", company, f"Filing at {company}.", ADVERTS[0][3]))
    assert main(["--root", str(tmp_path), "--handle", "ada"]) == 0
    said = _to_be_said(capsys.readouterr().out)
    assert any(line.startswith('no offer has a total: {"offers": 2') for line in said)
