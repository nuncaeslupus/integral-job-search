"""Step 12 drills for AI-era interview formats."""

from __future__ import annotations

import pytest

from integral.interview_formats import FORMATS, LANGUAGES, drill, offer, select

PROCESS = {
    "live_coding_with_ai": {
        "en": "A live coding round where you may use an AI assistant.",
        "es": "Una ronda de código en directo con un asistente de IA.",
        "ca": "Una ronda de codi en directe amb un assistent d'IA.",
    },
    "review_ai_code": {
        "en": "You will do a code review of generated code.",
        "es": "Haréis una revisión de código.",
        "ca": "Farem una revisió de codi.",
    },
    "take_home_defended": {
        "en": "A take-home, which you then defend.",
        "es": "Una prueba para casa que luego defiendes.",
        "ca": "Una prova per a casa que després defensaràs.",
    },
    "changing_requirements": {
        "en": "A system design discussion.",
        "es": "Una sesión de diseño de sistemas.",
        "ca": "Una sessió de disseny de sistemes.",
    },
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("fmt", [f.id for f in FORMATS])
def test_each_format_has_a_drill_in_every_language(fmt: str, language: str) -> None:
    assert drill(fmt, language).strip()


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("fmt", PROCESS)
def test_a_process_naming_a_format_selects_it(fmt: str, language: str) -> None:
    assert [f.id for f in select(PROCESS[fmt][language])] == [fmt]


@pytest.mark.parametrize("language", LANGUAGES)
def test_an_advert_naming_none_offers_the_choice(language: str) -> None:
    assert select("Three rounds, the last with the team.") == ()
    assert len(offer("Three rounds, the last with the team.", language)) == len(FORMATS)
