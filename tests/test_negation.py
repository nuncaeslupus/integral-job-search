"""T16 — negation scope: a negator governs its own clause, and nothing past it.

Written against the committed dimension model and corpus, like `test_extract.py`,
because the failures this suite exists for were found in real adverts and not in
a fixture: a `sin` at the end of one sentence was inverting a cue in the next.
"""

from __future__ import annotations

import pytest

from integral.dimensions import DEFAULT_DIMENSIONS_DIR as DIMS_DIR
from integral.dimensions import Dimension, Language, load_dimensions
from integral.extraction import (
    NormalisedAd,
    _is_negated,
    _normalise_labelled,
    cue_findings,
    evaluation_labels,
    negation_audit,
)
from integral.harness import DEFAULT_STORE_PATH as STORE
from integral.harness import Label, LabelledAd, Span, load_store


def _ad(text: str, language: Language = "es") -> NormalisedAd:
    return NormalisedAd(offer_id="t16", language=language, text=text, title="t", company="c")


@pytest.fixture(scope="module")
def dimensions() -> dict[str, Dimension]:
    return {d.id: d for d in load_dimensions(DIMS_DIR)}


def test_negated_cue_reads_as_absent_not_missing(dimensions: dict[str, Dimension]) -> None:
    """ "No on-call" scores the lowest rung of a unipolar scale; it does not go missing."""
    found = cue_findings(
        _ad("Horario de oficina sin turnos ni guardias."), dimensions["on_call_load"]
    )
    assert found is not None, "a negated cue must still produce a score"
    assert found.negated is True
    assert found.value == 0.0


def test_negator_does_not_reach_past_a_full_stop(dimensions: dict[str, Dimension]) -> None:
    """`manfred-8392`: "sin ambigüedades. **El inglés fluido" is not a negation."""
    found = cue_findings(
        _ad(
            "Comunicas de forma directa y sin ambigüedades. **El inglés fluido** es imprescindible."
        ),
        dimensions["english_demand"],
    )
    assert found is not None
    assert found.negated is False


def test_negator_does_not_reach_past_a_line_break() -> None:
    """`remotive-2091075`: a `not` in one bullet does not negate the next one.

    Asserted on the predicate rather than on a score, because the dimension this
    was found on is bipolar and would return `None` for the unrelated reason
    that one match cannot settle a bipolar scale.
    """
    text = "- Hunting new business, not just worked warm leads\n\n- Able to work autonomously"
    assert _is_negated(text, text.index("autonomously"), "en") is False


def test_negator_still_reaches_across_a_comma(dimensions: dict[str, Dimension]) -> None:
    """`manfred-8389`: a comma is not a clause boundary — "no harás guardias" negates."""
    found = cue_findings(
        _ad("Durante tus primeros 6 meses, no harás guardias."), dimensions["on_call_load"]
    )
    assert found is not None
    assert found.negated is True


def test_no_negation_leaks_across_a_boundary_in_the_corpus(
    dimensions: dict[str, Dimension],
) -> None:
    """The corpus-wide property T16 owns, asserted where the evidence file records it."""
    audit = negation_audit(load_store(STORE), list(dimensions.values()))
    assert audit["negation_scope_leaks"] == 0, audit["negation_firings"]


def test_recall_is_refused_while_the_corpus_cannot_carry_it(
    dimensions: dict[str, Dimension],
) -> None:
    """T59's placeholder, asserting the refusal rather than describing it.

    Null and `unmeasured`, never 0.0 and never absent — D-2's third outcome. When
    the corpus grows past the floor, `negation_audit` raises instead of quietly
    keeping this shape, and this test is what fails to say so.
    """
    store = load_store(STORE)
    audit = negation_audit(store, list(dimensions.values()))
    assert audit["extraction_negation_recall"] is None
    assert audit["negation_status"] == "unmeasured"
    assert audit["negated_label_count"] < audit["negation_label_floor"]

    # The denominator is the **evaluation** split, because this is a score and D-2
    # binds scores to held-out data. Counting every label in the store would let
    # the labels that shaped the model unblock a measurement of the model against
    # itself, and would trip the placeholder raise on the wrong population.
    expected = [label for _, label in evaluation_labels(store) if label.negated]
    assert audit["negated_label_count"] == len(expected)


def _negated_ad(index: int, text: str, quote: str, dimension: str = "on_call_load") -> LabelledAd:
    """One evaluation-split ad carrying a single negated label on `dimension`."""
    start = text.index(quote)
    return LabelledAd(
        id=f"t59-{index}",
        language="es",
        text=text,
        source_url="https://example.invalid/t59",
        split="evaluation",
        labels=[
            Label(
                dimension=dimension,
                value=0.0,
                spans=[Span(start=start, end=start + len(quote))],
                negated=True,
                labeller="fixture",
            )
        ],
    )


def test_recall_is_scored_once_the_floor_is_met(dimensions: dict[str, Dimension]) -> None:
    """The floor's tenth label scores the corpus; it does not break the build.

    Nine adverts phrase the denial the cue set reaches, one phrases it a way no
    cue does. Ten labels is the floor exactly, so this fixture is also the
    assertion that the boundary is `>=` and not `>`.
    """
    store = [
        _negated_ad(i, "Puesto estable. Sin guardias ni retenes.", "guardias") for i in range(9)
    ]
    store.append(_negated_ad(9, "Olvídate de las llamadas nocturnas.", "llamadas nocturnas"))

    audit = negation_audit(store, list(dimensions.values()))

    assert audit["negated_label_count"] == 10
    assert audit["negation_status"] == "measured"
    assert audit["extraction_negation_recall"] == 0.9
    assert audit["negation_recall_hits"] == 9
    assert audit["negation_recall_misses"] == ["t59-9/on_call_load: no cue settled the dimension"]


def test_a_settled_but_unnegated_dimension_is_a_miss_not_a_hit(
    dimensions: dict[str, Dimension],
) -> None:
    """The other way recall fails, and the reason that distinguishes it.

    The cue fires and settles `on_call_load`, but the negator sits on the far
    side of a full stop, so the extractor reads a rotation where a person read a
    denial. Silently excluding this — as excluding the unsettled case would —
    is how a recall number reaches 1.0 by construction.
    """
    text = "No trabajarás los fines de semana. Guardias en rotación semanal."
    store = [_negated_ad(i, text, "Guardias") for i in range(10)]

    audit = negation_audit(store, list(dimensions.values()))

    assert audit["extraction_negation_recall"] == 0.0
    assert audit["negation_recall_misses"][0].endswith("settled, but not as negated")


def test_an_unknown_dimension_lowers_recall_rather_than_the_denominator(
    dimensions: dict[str, Dimension],
) -> None:
    """A typo'd dimension must not be able to raise the score by leaving."""
    store = [
        _negated_ad(i, "Puesto estable. Sin guardias ni retenes.", "guardias") for i in range(10)
    ]
    store[0].labels[0] = store[0].labels[0].model_copy(update={"dimension": "on_call_lod"})

    audit = negation_audit(store, list(dimensions.values()))

    assert audit["negated_label_count"] == 10
    assert audit["extraction_negation_recall"] == 0.9
    assert audit["negation_recall_misses"] == ["t59-0/on_call_lod: no such dimension"]


def test_a_denies_hit_is_not_credited_to_the_scope_rule(
    dimensions: dict[str, Dimension],
) -> None:
    """Perfect recall, half of it earned by vocabulary the cue set already had.

    `sin viajes` is a `denies` cue — the negator is inside the pattern, so
    matching it proves nothing about T16's backward-looking scope rule. `no hace
    guardias` reaches the same verdict the other way: the bare `guardias` cue is
    `negatable` and only the scope rule makes it negative. (`sin guardias` would
    *not* do — it is its own `denies` cue and `cue_findings` drops the narrower
    `guardias` match contained inside it, so nothing negatable survives.)
    Counting both mechanisms as one number is what T59's task file forbids, and
    this is what stops it: recall is 1.0 and the split says only half of it
    tested the rule.

    The per-language counts come along because they are the same failure at a
    different grain — a floor that is a bare total lets ten Spanish labels score
    a number reported for ES, EN and CA alike.
    """
    store = [
        _negated_ad(i, "Puesto estable. El equipo no hace guardias.", "guardias") for i in range(5)
    ]
    store += [
        _negated_ad(5 + i, "Trabajo estable. Sin viajes.", "Sin viajes", "travel_requirement")
        for i in range(5)
    ]

    audit = negation_audit(store, list(dimensions.values()))

    assert audit["extraction_negation_recall"] == 1.0
    assert audit["negation_recall_hits_by_mechanism"] == {
        "scope_only": 5,
        "denies_only": 5,
        "both": 0,
    }
    assert audit["negated_label_count_by_language"] == {"en": 0, "es": 10, "ca": 0}


def test_a_hit_both_mechanisms_earn_is_credited_to_neither(
    dimensions: dict[str, Dimension],
) -> None:
    """The case that made `scope` overstate itself, from the second read of #318.

    `"Sin guardias. El equipo no tiene guardias."` carries both: the `denies` cue
    `sin\\s+guardias` matches the first sentence, and in the second the bare
    `guardias` cue survives (nothing longer contains it) and `_is_negated` reads
    the preceding `no`. The scope rule really did fire — and the cue set would
    have reached the same verdict without it, so crediting the hit to `scope`
    says the rule recovered a negation the cue could not see, which is false of
    this advert.

    `both` is the honest row. Before the fix this returned
    `{"scope": 1, "denies": 0}`; the assertion below is what a regression would
    have to change.
    """
    store = [
        _negated_ad(i, "Sin guardias. El equipo no tiene guardias.", "guardias") for i in range(10)
    ]

    audit = negation_audit(store, list(dimensions.values()))

    assert audit["extraction_negation_recall"] == 1.0
    assert audit["negation_recall_hits_by_mechanism"] == {
        "scope_only": 0,
        "denies_only": 0,
        "both": 10,
    }


def test_the_three_mechanism_rows_sum_to_the_hit_count(
    dimensions: dict[str, Dimension],
) -> None:
    """A partition, asserted as one — nothing checked this before.

    Run over the real store rather than a fixture: the invariant is about the
    tally, so the value of running it here is that it holds over whatever the
    corpus becomes, including a shape nobody has written a fixture for.
    """
    audit = negation_audit(load_store(STORE), list(dimensions.values()))

    assert (
        sum(audit["negation_recall_hits_by_mechanism"].values()) == (audit["negation_recall_hits"])
    )


def test_a_field_table_answer_does_not_deny_the_next_field(
    dimensions: dict[str, Dimension],
) -> None:
    """`tecnoempleo-799b12ca520d03c0e743`: the `No` answers the field before it.

    The advert is a flattened field table with no punctuation, so the scope of that
    `No` is unclear and the on-call field stays unread, whatever its own answer is.
    """
    for answer in ("No", "Si"):
        text = f"Gestión de equipos No Viajes o guardias {answer} Idioma requerido Español"
        assert cue_findings(_ad(text), dimensions["on_call_load"]) is None


# (language, dimension, sentence, the value the sentence states). `None` where the
# sentence denies one degree and leaves the others open, or contradicts itself.
_READ: list[tuple[Language, str, str, float | None]] = [
    ("en", "remote_arrangement", "The role is fully remote.", 1.0),
    ("es", "remote_arrangement", "Trabajo 100% remoto.", 1.0),
    ("ca", "remote_arrangement", "Feina 100% remota.", 1.0),
    ("en", "on_call_load", "You will join an on-call rotation.", 0.8),
    ("es", "on_call_load", "Se hacen guardias rotativas.", 0.8),
    ("ca", "on_call_load", "Es fan guàrdies cada mes.", 0.8),
    ("es", "english_demand", "Se requiere inglés avanzado.", 0.9),
    ("ca", "english_demand", "Cal anglès avançat.", 0.9),
    ("en", "schedule_flexibility", "We offer flexible hours.", 0.7),
    ("en", "on_call_load", "There is no on-call rotation.", 0.0),
    ("en", "on_call_load", "You will not be part of an on-call rotation.", 0.0),
    ("en", "on_call_load", "This role doesn't have an on-call rotation.", 0.0),
    ("en", "on_call_load", "You will never have on-call shifts.", 0.0),
    ("en", "on_call_load", "A calm job without an on-call rota.", 0.0),
    ("es", "on_call_load", "No hay guardias ni viajes.", 0.0),
    ("es", "on_call_load", "El equipo no hace guardias.", 0.0),
    ("es", "on_call_load", "Horario de oficina sin turnos ni guardias.", 0.0),
    ("es", "on_call_load", "No tendrás que hacer guardias.", 0.0),
    ("es", "on_call_load", "Nunca harás guardias.", 0.0),
    ("es", "on_call_load", "Sin guardias.", 0.0),
    ("es", "on_call_load", "No hay ningún tipo de guardias.", 0.0),
    ("ca", "on_call_load", "No hi ha guàrdies.", 0.0),
    ("ca", "on_call_load", "No es fan guàrdies ni torns.", 0.0),
    ("ca", "on_call_load", "Sense torns ni guàrdies.", 0.0),
    ("ca", "on_call_load", "Mai faràs guàrdies.", 0.0),
    ("en", "commute_burden", "You do not need a driving licence.", 0.0),
    ("en", "commute_burden", "No driving licence required.", 0.0),
    ("en", "schedule_flexibility", "We do not offer flexible hours.", 0.0),
    ("en", "commute_burden", "You don't need your own car.", 0.0),
    ("es", "process_formality", "Trabajamos sin sprints.", -0.5),
    ("en", "process_formality", "We do not use scrum.", -0.5),
    ("ca", "process_formality", "No fem sprints.", -0.5),
    ("en", "remote_arrangement", "This is not a fully remote position.", None),
    ("es", "remote_arrangement", "El puesto no es 100% remoto.", None),
    ("ca", "remote_arrangement", "El lloc no és 100% remot.", None),
    ("en", "remote_arrangement", "This is not a hybrid role.", None),
    ("es", "english_demand", "No es necesario inglés avanzado.", None),
    ("ca", "english_demand", "No cal anglès avançat.", None),
    ("es", "contract_stability", "No ofrecemos contrato indefinido.", None),
    ("es", "travel_requirement", "No hay viajes frecuentes.", None),
    ("en", "wellbeing_benefits", "We do not provide private health insurance.", None),
    ("es", "travel_requirement", "No se requiere disponibilidad para viajar.", None),
    ("en", "travel_requirement", "No relocation needed.", 0.0),
    ("es", "remote_arrangement", "Trabajo 100% remoto, no híbrido.", 1.0),
    ("en", "remote_arrangement", "Fully remote, not hybrid.", 1.0),
    ("ca", "remote_arrangement", "100% remot, no híbrid.", 1.0),
    ("en", "remote_arrangement", "Not fully remote: we are hybrid.", 0.5),
    ("es", "remote_arrangement", "No es híbrido, es 100% remoto.", 1.0),
    ("es", "remote_arrangement", "No es presencial, es 100% remoto.", 1.0),
    ("es", "remote_arrangement", "No es presencial sino 100% remoto.", 1.0),
    ("ca", "remote_arrangement", "No és híbrid sinó 100% remot.", 1.0),
    ("en", "remote_arrangement", "We have no office, so the role is fully remote.", 1.0),
    ("en", "remote_arrangement", "There is no office because we are fully remote.", 1.0),
    ("en", "remote_arrangement", "No office here, we are fully remote.", 1.0),
    ("en", "remote_arrangement", "No relocation needed and the role is fully remote.", 1.0),
    ("es", "remote_arrangement", "No tenemos oficina, así que el puesto es 100% remoto.", 1.0),
    ("es", "remote_arrangement", "No hay oficina y el trabajo es 100% remoto.", 1.0),
    ("es", "remote_arrangement", "Sin oficina pero 100% remoto.", 1.0),
    ("ca", "remote_arrangement", "No tenim oficina, per tant la feina és 100% remota.", 1.0),
    ("ca", "remote_arrangement", "Sense oficina però 100% remot.", 1.0),
    ("es", "english_demand", "No te pediremos viajar, pero sí inglés fluido.", 0.9),
    ("en", "english_demand", "No degree needed but fluent English is a must.", 1.0),
    ("en", "english_demand", "No degree needed but fluent English is required.", 1.0),
    ("ca", "english_demand", "No cal experiència però sí anglès avançat.", 0.9),
    ("es", "on_call_load", "No hay viajes, aunque sí guardias.", 0.8),
    ("ca", "on_call_load", "No hi ha viatges, encara que sí guàrdies.", 0.8),
    ("en", "on_call_load", "You will not travel but you will join the on-call rotation.", 0.8),
    ("en", "remote_arrangement", "No experience required. Fully remote.", 1.0),
    ("es", "contract_stability", "Sin experiencia previa. Contrato indefinido.", 0.9),
    ("en", "on_call_load", "No-nonsense team with an on-call rotation.", 0.8),
    ("en", "travel_requirement", "No office, but business trips happen every month.", 0.9),
    ("en", "remote_arrangement", "Not just remote-friendly: we are fully remote.", 1.0),
    ("en", "schedule_flexibility", "We offer not only flexible hours but also free lunch.", 0.7),
    ("en", "on_call_load", "Not only on-call shifts but also weekend work.", 0.8),
    ("es", "on_call_load", "No solo harás guardias, también soporte.", 0.8),
    ("es", "english_demand", "No solo inglés avanzado, sino también francés.", 0.9),
    ("ca", "on_call_load", "No només guàrdies, també suport.", 0.8),
    ("es", "remote_arrangement", "No es solo 100% remoto, sino también flexible.", 1.0),
    (
        "en",
        "on_call_load",
        "No on-call rotation for the first six months, then you join the on-call rotation.",
        None,
    ),
    ("es", "on_call_load", "Sin guardias el primer año. Después, guardias semanales.", None),
    ("en", "team_autonomy", "No micromanagement, so you have autonomy and real ownership.", 0.7),
    ("es", "on_call_load", "Nada de guardias.", 0.0),
    ("ca", "on_call_load", "Res de guàrdies.", 0.0),
    ("es", "on_call_load", "No hace falta que hagas guardias.", 0.0),
    ("en", "work_intensity", "No work-life balance here.", 0.6),
    ("en", "stack_modernity", "You will not work with microservices.", None),
    ("es", "stack_modernity", "No se utilizan microservicios.", None),
    ("en", "on_call_load", "No, you will be part of the on-call rotation.", 0.8),
    ("es", "on_call_load", "Ni viajes ni guardias.", 0.0),
    ("en", "on_call_load", "Neither travel nor on-call shifts.", 0.0),
    ("es", "commute_burden", "No se necesita vehículo propio.", None),
    ("es", "travel_requirement", "Sin viajes, contrato indefinido.", 0.0),
    ("en", "travel_requirement", "No travel, nights or weekend work.", 0.0),
    ("en", "english_demand", "No English or German required.", 0.0),
    ("en", "english_demand", "No travel, nights or English required.", 0.0),
    ("es", "english_demand", "El inglés, aunque valorable, no es necesario.", 0.0),
    ("en", "remote_arrangement", "Are you looking for a fully remote job?", 1.0),
    ("es", "english_demand", "¿Hablas inglés fluido?", 0.9),
    ("es", "on_call_load", "No hay viajes y no hay guardias.", 0.0),
    ("es", "on_call_load", "No hay guardias, no viajarás.", 0.0),
    ("es", "on_call_load", "No hay guardias porque no trabajamos de noche.", 0.0),
    ("en", "remote_arrangement", "Not a hybrid role today. A hybrid week comes later.", None),
]

# The negator's scope is unclear, so the rules give no value and the model reads it.
_LEFT_UNREAD: list[tuple[Language, str, str]] = [
    ("en", "remote_arrangement", "No office, fully remote."),
    ("es", "remote_arrangement", "Sin oficina: 100% remoto."),
    ("ca", "remote_arrangement", "Sense oficina, 100% remot."),
    ("en", "remote_arrangement", "No office and fully remote work."),
    ("en", "remote_arrangement", "No doubt fully remote."),
    ("es", "remote_arrangement", "No es un puesto presencial: 100% remoto."),
    ("en", "english_demand", "No degree needed, fluent English required."),
    ("en", "on_call_load", "No nights, weekends or on-call shifts."),
    ("es", "on_call_load", "Sin turnos, guardias ni viajes."),
    ("ca", "on_call_load", "Sense torns, guàrdies ni viatges."),
    ("en", "on_call_load", "You will not be bored by the on-call rotation."),
    ("es", "on_call_load", "No te aburrirás con las guardias."),
    ("ca", "on_call_load", "No t'avorriràs amb les guàrdies."),
    ("en", "on_call_load", "There is no regular on-call rotation."),
    ("en", "remote_arrangement", "We are not yet fully remote."),
    ("en", "schedule_flexibility", "We never go without flexible hours."),
    ("en", "commute_burden", "We do not hire people without a driving licence."),
    ("es", "on_call_load", "No hay semana que no haya guardias."),
    ("ca", "on_call_load", "No hi ha setmana que no facis guàrdies."),
    ("en", "commute_burden", "Candidates without a driving licence will not be considered."),
    ("en", "on_call_load", "Do you want no on-call rotation?"),
    ("es", "on_call_load", "¿No quieres hacer guardias?"),
    ("ca", "on_call_load", "No vols fer guàrdies?"),
    ("es", "on_call_load", "¿No tienes guardias?"),
    ("en", "commute_burden", "If you do not have a driving licence, tell us."),
    ("es", "on_call_load", "Si no haces guardias, cobras menos."),
    ("es", "on_call_load", "Gestión de equipos No Viajes o guardias Si"),
    ("en", "commute_burden", "We never said you do not need a driving licence."),
    ("es", "team_autonomy", "No hay falta de autonomía."),
    ("en", "team_autonomy", "There are no ownership problems."),
    ("en", "on_call_load", "No on-call rotation until your second year."),
    ("es", "on_call_load", "No harás guardias hasta el segundo año."),
    ("ca", "on_call_load", "No faràs guàrdies fins al segon any."),
    ("es", "on_call_load", "No trabajarás sin guardias."),
    ("en", "commute_burden", "You cannot do this job without a driving licence."),
    ("en", "travel_requirement", "You do not mind business trips."),
    ("en", "on_call_load", "This is no agency with an on-call rotation."),
    ("en", "remote_arrangement", "You won't be bored in our fully remote team."),
    ("en", "english_demand", "No degree needed and English is required."),
    ("en", "remote_arrangement", "We never say it, or that we are fully remote."),
    ("es", "on_call_load", "No es que haya guardias, es que hay soporte."),
    ("es", "on_call_load", "Gestión de equipos No Guardias Sí"),
    # A negator inside a relative or "when" clause does not deny for the advert.
    ("en", "commute_burden", "Applicants who don't have a driving licence will be rejected."),
    (
        "en",
        "commute_burden",
        "This role is unsuitable for anyone who doesn't have a driving licence.",
    ),
    (
        "en",
        "commute_burden",
        "Applications from candidates who don't have a driving licence are discarded.",
    ),
    ("en", "commute_burden", "The job is impossible for those who don't have a driving licence."),
    ("en", "commute_burden", "Please skip this ad when you don't have a driving licence."),
    ("en", "on_call_load", "People who can't do on-call shifts are a poor fit."),
    ("en", "on_call_load", "Unsuitable for people who can't work on-call shifts."),
    ("en", "on_call_load", "The weeks you aren't on on-call duty are quiet."),
]


@pytest.mark.parametrize(("language", "dimension", "text", "value"), _READ)
def test_a_negator_governs_only_its_own_cue(
    dimensions: dict[str, Dimension],
    language: Language,
    dimension: str,
    text: str,
    value: float | None,
) -> None:
    found = cue_findings(_ad(text, language), dimensions[dimension])
    assert (None if found is None else found.value) == value


@pytest.mark.parametrize(("language", "dimension", "text"), _LEFT_UNREAD)
def test_an_unclear_scope_leaves_the_dimension_unread(
    dimensions: dict[str, Dimension], language: Language, dimension: str, text: str
) -> None:
    assert cue_findings(_ad(text, language), dimensions[dimension]) is None


def test_no_shipped_cue_scores_a_unipolar_dimension_below_zero(
    dimensions: dict[str, Dimension],
) -> None:
    """Over the real adverts: a unipolar score is a magnitude and never negative."""
    for ad in load_store(STORE):
        for dimension in dimensions.values():
            if dimension.polarity == "unipolar":
                found = cue_findings(_normalise_labelled(ad), dimension)
                assert found is None or found.value >= 0, f"{ad.id}/{dimension.id}"
