"""T180: the candidate writes the letter first; the package records who wrote each paragraph."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from integral import application_authorship as aa
from integral.application_authorship import (
    AUTHORS,
    SECTION,
    AuthorshipError,
    check_authorship,
    check_package,
    harvest_draft,
    letter_paragraphs,
)
from integral.identity import ProfileStore, create_profile
from integral.profile import EvidenceLog

SKILL = Path(__file__).resolve().parent.parent / ".claude/skills/step-11-application/SKILL.md"

DRAFT = (
    "Vaig estar a l'altra banda d'aquesta conversa. Era la compradora a qui venien.\n\n"
    "El biaix de gènere als laboratoris em preocupa."
)
# ids[0], ids[1], ids[2] are the three sentences above, in order.
LETTER = (
    "Estimats,\n\n"
    "Vaig estar a l'altra banda d'aquesta conversa.\n\n"
    "El biaix de gènere als laboratoris em preocupa.\n\n"
    "Era la compradora a qui venien, i ho recordo bé."
)


@pytest.fixture
def store(tmp_path: Path) -> ProfileStore:
    root = tmp_path / "profiles"
    identity = create_profile(root, "Vero", handle="vero", language="ca")
    return ProfileStore(root, identity.handle)


def table(*rows: str) -> str:
    head = (
        "# Trazabilitat\n\n## Authorship\n\n"
        "| Paragraph | Author | Evidence | Changes |\n|---|---|---|---|\n"
    )
    return head + "\n".join(rows) + "\n"


def rows_for(ids: list[str], **override: str) -> list[str]:
    base = {
        "1": "| 1 | assistant | | |",
        "2": f"| 2 | candidate | {ids[0]} | |",
        "3": f"| 3 | candidate | {ids[2]} | |",
        "4": f"| 4 | edited | {ids[1]} | added a clause at the end |",
    }
    base.update(override)
    return [base[k] for k in sorted(base)]


def good(ids: list[str], **override: str) -> str:
    return table(*rows_for(ids, **override))


def check(store: ProfileStore, letter: str, trazabilidad: str):  # type: ignore[no-untyped-def]
    return check_authorship(letter, trazabilidad, EvidenceLog(store))


# --- the two named tests -------------------------------------------------------


def test_package_records_authorship_per_paragraph(store: ProfileStore, tmp_path: Path) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="2026-09-15T10:00:00Z")
    version = tmp_path / "v1"
    version.mkdir()
    (version / "carta.md").write_text(LETTER, encoding="utf-8")

    (version / "trazabilidad.md").write_text(good(ids), encoding="utf-8")
    assert check_package(version, store).ok

    # Each of these claims no candidate source (or no author) for some paragraph.
    broken = {
        "no table at all": "# Trazabilitat\n",
        "paragraph 4 has no row": table(*rows_for(ids)[:3]),
        "candidate with no source": good(ids, **{"2": "| 2 | candidate | | |"}),
        "edited with no source": good(ids, **{"4": "| 4 | edited | | x |"}),
        "source is not in the log": good(ids, **{"2": "| 2 | candidate | ev-009999 | |"}),
        "assistant borrowing a source": good(ids, **{"1": f"| 1 | assistant | {ids[0]} | |"}),
        "unknown author": good(ids, **{"1": "| 1 | model | | |"}),
        "duplicate row": good(ids) + "| 2 | assistant | | |\n",
        "row for a paragraph the letter lacks": good(ids) + "| 5 | assistant | | |\n",
    }
    for label, trazabilidad in broken.items():
        (version / "trazabilidad.md").write_text(trazabilidad, encoding="utf-8")
        assert not check_package(version, store).ok, label


def test_candidate_draft_sentences_reach_the_evidence_log(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="2026-09-15T10:00:00Z")
    rows = {r.id: r for r in EvidenceLog(store).rows()}
    assert [rows[i].text for i in ids] == [
        "Vaig estar a l'altra banda d'aquesta conversa.",
        "Era la compradora a qui venien.",
        "El biaix de gènere als laboratoris em preocupa.",
    ]
    for row in rows.values():
        assert row.kind == "candidate_statement"
        assert row.source == "application_draft"
        assert row.step == "application"


# --- the properties behind them ------------------------------------------------


def test_harvest_is_idempotent_and_adds_only_new_sentences(store: ProfileStore) -> None:
    first = harvest_draft(store, DRAFT, recorded_at="t1")
    second = harvest_draft(store, DRAFT + " Una frase nova.", recorded_at="t2")
    assert second[:3] == first and len(second) == 4
    assert len(EvidenceLog(store).rows()) == 4


def test_a_retracted_harvest_row_no_longer_authorises_a_paragraph(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    EvidenceLog(store).append(
        recorded_at="t2",
        step="application",
        kind="retraction",
        text="withdrawn",
        source="application_draft",
        retracts=ids[0],
    )
    report = check(store, LETTER, good(ids))
    assert not report.ok and any(ids[0] in d for d in report.defects)


def test_a_source_from_another_kind_of_row_does_not_count(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    other = EvidenceLog(store).append(
        recorded_at="t",
        step="application",
        kind="statement",
        text="Vaig estar a l'altra banda d'aquesta conversa.",
        source="application_draft",
    )
    assert not check(store, LETTER, good(ids, **{"2": f"| 2 | candidate | {other.id} | |"})).ok


def test_paragraph_count_is_derived_from_the_letter(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    assert check(store, LETTER, good(ids)).ok
    assert not check(store, LETTER + "\n\nUn cinquè paràgraf.", good(ids)).ok
    assert letter_paragraphs("Un.\n\nDos.\n\n\n\nTres.") == ["Un.", "Dos.", "Tres."]


def test_an_empty_draft_is_not_harvested(store: ProfileStore) -> None:
    with pytest.raises(AuthorshipError):
        harvest_draft(store, " \n\n ", recorded_at="t")
    assert EvidenceLog(store).rows() == []


def test_the_author_set_is_closed_even_when_the_source_is_live(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    for name in ("Claude", "model", "co-written", ""):
        row = f"| 2 | {name} | {ids[0]} | |"
        report = check(store, LETTER, good(ids, **{"2": row}))
        assert not report.ok and any("is not one of" in d for d in report.defects), name


def test_a_candidate_row_is_exactly_the_cited_sentences(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    other = "Sóc una professional apassionada amb una sòlida trajectòria."
    cases = {
        "an unrelated paragraph": LETTER.replace(
            "El biaix de gènere als laboratoris em preocupa.", other
        ),
        "a cited sentence plus one more": LETTER.replace("em preocupa.", "em preocupa. I molt."),
        "the sentences in another order": LETTER.replace(
            "Vaig estar a l'altra banda d'aquesta conversa.",
            "Era la compradora a qui venien. Vaig estar a l'altra banda d'aquesta conversa.",
        ),
    }
    for label, letter in cases.items():
        assert not check(store, letter, good(ids)).ok, label
    # Whitespace is not a change.
    spaced = LETTER.replace("banda d'aquesta", "banda   d'aquesta")
    assert check(store, spaced, good(ids)).ok
    # Another candidate's package cites ev-000001 too: ids are per-log, so the text must agree.
    foreign = LETTER.replace("Vaig estar a l'altra banda d'aquesta conversa.", other)
    assert not check(store, foreign, good(ids)).ok


def test_an_edited_row_may_rewrite_its_sentence_but_not_add_one(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    sentence = "Era la compradora a qui venien, i ho recordo bé."
    # a tightening or a translation of the cited sentence is an edit
    for rewrite in ("Era la compradora i ho recordo.", "She was the buyer they sold to."):
        assert check(store, LETTER.replace(sentence, rewrite), good(ids)).ok, rewrite
    # the cited sentence with two sentences of the assistant's own appended is not
    padded = "Era la compradora a qui venien. Sóc la millor candidata. Em encantaria treballar-hi."
    report = check(store, LETTER.replace(sentence, padded), good(ids))
    assert not report.ok and any("sentence the cited ones lack" in d for d in report.defects)
    # the appended sentence is no less one for a semicolon, a colon or a missing space
    for tail in (
        "Era la compradora a qui venien; sóc la millor candidata i m'encantaria treballar-hi.",
        "Era la compradora a qui venien.Sóc la millor candidata.",
        "Era la compradora a qui venien: sóc la millor candidata, apassionada i proactiva.",
    ):
        assert not check(store, LETTER.replace(sentence, tail), good(ids)).ok, tail
    # nor is the cited sentence untouched: that is a `candidate` paragraph
    report = check(store, LETTER.replace(sentence, "Era la compradora a qui venien."), good(ids))
    assert not report.ok and any("exactly the cited words" in d for d in report.defects)


@pytest.mark.parametrize(
    "cell", ["", " ", "-", "—", "\u2013", "none", "None", "NONE", "N/A", "n/a", "No changes", "..."]
)
def test_an_edited_row_must_name_a_change(store: ProfileStore, cell: str) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    row = f"| 4 | edited | {ids[1]} | {cell} |"
    assert not check(store, LETTER, good(ids, **{"4": row})).ok


def test_a_heading_in_the_letter_is_refused(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    for heading in ("# Sóc la millor candidata.", "#Compromís", "### Motivació"):
        report = check(store, heading + "\n\n" + LETTER, good(ids))
        assert not report.ok and any("heading" in d for d in report.defects), heading


def test_a_non_ascii_digit_paragraph_number_is_a_defect_not_a_crash(store: ProfileStore) -> None:
    ids = harvest_draft(store, DRAFT, recorded_at="t")
    assert not check(store, LETTER, good(ids) + "| ² | assistant | | |\n").ok


# --- the skill states the rule, and states it as the code does ------------------

RULE = [
    "The skill never writes a letter the candidate has not written first.",
    "What the skill produces from the candidate's draft is an edit: their text with named "
    "changes, each one a sentence they can veto.",
    "A sentence the skill wrote and the candidate did not say is marked assistant in "
    "trazabilidad.md.",
    "Every sentence of the candidate's draft is harvested to the evidence log in the same pass.",
]

# The skill's spoken lines (the quoted lines of its `text` fences) are a closed set: a line
# the assistant would say about the letter is either one of these or a change to this list.
SPOKEN = [
    "I'd recommend applying anyway — Kubernetes is the only gap and the rest of the advert is "
    "ground you hold. You can address the gap in your own letter. Or we can leave this one. Which?",
    "Going through your letter and pulling the CV together for this one — this takes a moment.",
    "Thanks for waiting — here's your letter with my changes marked, and the CV. …",
    "That's the CV and your letter for the Girona role. I left your wording alone except for two "
    "marked changes, led the CV with the migration work and left out the teaching — say if any "
    "of that is wrong. I'd send it today rather than polish it, because the posting is already "
    "a fortnight old. Ready to send, or sit on it?",
]
_SESSION_VERB = re.compile(
    r"\b(draft(?:s|ed|ing)?|compos(?:e|es|ed|ing)|writ(?:e|es|ing)|wrote|generat(?:e|es|ed|ing)"
    r"|produc(?:e|es|ed|ing)|prepar(?:e|es|ed|ing)|build(?:s|ing)?|redacta\w*)\b",
    re.I,
)


def spoken_lines(text: str) -> list[str]:
    """Quoted lines inside the skill's `text` fences that talk about the letter or the draft."""
    out: list[str] = []
    in_text = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_text = not in_text and line[3:].strip() == "text"
        elif in_text and line.startswith('"') and re.search(r"letter|carta|draft|CV", line, re.I):
            out.append(line.strip('"'))
    return out


def _skill() -> str:
    return SKILL.read_text(encoding="utf-8")


def test_skill_carries_the_rule_verbatim_in_its_fence() -> None:
    fence = re.search(r"The rule, verbatim.*?```text\n(.*?)```", _skill(), re.S)
    assert fence is not None
    # Each rule sentence is one line in the fence; compare joined text so wrapping is free.
    assert " ".join(fence.group(1).split()) == " ".join(RULE)


def test_the_skills_spoken_lines_about_the_letter_are_the_closed_set() -> None:
    spoken = spoken_lines(_skill())
    assert [ln for ln in spoken if "letter" in ln or "carta" in ln.lower()] == SPOKEN
    # A line that would have passed the old word lists: no "letter", the assistant as author.
    for said in (
        "Thanks for waiting — here's the draft.",
        "I wrote up a cover note",
        "Redacta la carta",
    ):
        assert said not in spoken


def test_no_instruction_has_the_session_write_the_letter_first() -> None:
    text = _skill()
    # And the prohibition itself is there: an instruction line that forbids composing it.
    assert any(
        _SESSION_VERB.search(ln) and re.search(r"letter", ln) and re.match(r"\s*- Never\b", ln)
        for ln in text.splitlines()
    )
    assert "Select from the store against what the advert asks for, draft, and show" not in text
    assert "draft a letter for them" not in text and "(headings excepted)" not in text


def test_skill_names_the_identifiers_the_code_checks() -> None:
    text = _skill()
    assert SECTION in text
    for author in AUTHORS:
        assert f"`{author}`" in text
    assert 'kind="candidate_statement"' in text and 'source="application_draft"' in text
    for fn in ("harvest_draft", "check_package"):
        assert f"integral.application_authorship.{fn}" in text
        assert callable(getattr(aa, fn))


def test_a_voice_preference_binds_the_assistant_and_edited_paragraphs_of_carta(
    store: ProfileStore,
) -> None:
    from integral.voice import record

    ids = harvest_draft(store, DRAFT, recorded_at="t")
    assert check(store, LETTER, good(ids)).ok
    record(EvidenceLog(store), "No 'estimats'.", (r"\bestimats\b",), at="2026-01-01")
    report = check(store, LETTER, good(ids))  # paragraph 1 is the assistant's
    assert any("paragraph 1" in d and "voice preference" in d for d in report.defects)
    record(EvidenceLog(store), "No 'recordo'.", (r"\brecordo\b",), at="2026-01-01")
    report = check(store, LETTER, good(ids))  # paragraph 4 is edited
    assert any("paragraph 4" in d and "voice preference" in d for d in report.defects)
    # the candidate's own words are not filtered
    record(EvidenceLog(store), "No 'biaix'.", (r"\bbiaix\b",), at="2026-01-01")
    assert not any("paragraph 3" in d for d in check(store, LETTER, good(ids)).defects)
