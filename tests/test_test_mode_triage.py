"""Ending a test session requires a recorded decision for every note (T213)."""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from integral.identity import ProfileStore, create_profile
from integral.profile import EvidenceLog
from integral.test_mode import NoteLedger, NoteRow, SessionRow, TallyRow, ledger_path

SCRIPT = Path(__file__).resolve().parents[1] / ".claude/skills/test-mode/scripts/query_notes.py"


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--id", "s1", "--input-dir", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _session(root: Path, notes: int = 2) -> None:
    ledger = NoteLedger(ledger_path(root, "s1"))
    ledger.open_session(SessionRow(session_id="s1", simulated=True, at="t"))
    for n in range(1, notes + 1):
        ledger.append(NoteRow(n=n, text=f"note {n}", step="step-00-identify", at="t"))


def test_undecided_note_fails_check_and_is_listed(tmp_path: Path) -> None:
    _session(tmp_path)
    result = _run(tmp_path, "--check")
    assert result.returncode == 1
    assert "1. note 1" in result.stderr and "2. note 2" in result.stderr


def test_check_passes_once_every_note_is_decided(tmp_path: Path) -> None:
    _session(tmp_path)
    assert _run(tmp_path, "--decide", "1", "seeded", "--task", "t-abc").returncode == 0
    assert _run(tmp_path, "--check").returncode == 1
    assert _run(tmp_path, "--decide", "2", "discarded", "--reason", "already known").returncode == 0
    assert _run(tmp_path, "--check").returncode == 0


def test_second_decision_is_refused(tmp_path: Path) -> None:
    _session(tmp_path, notes=1)
    assert _run(tmp_path, "--decide", "1", "seeded", "--task", "t-abc").returncode == 0
    again = _run(tmp_path, "--decide", "1", "discarded", "--reason", "changed my mind")
    assert again.returncode == 2
    assert "already has a decision" in again.stderr
    assert "seeded as t-abc" in _run(tmp_path).stdout


def test_decision_shows_in_the_review(tmp_path: Path) -> None:
    _session(tmp_path, notes=1)
    _run(tmp_path, "--decide", "1", "discarded", "--reason", "already known")
    assert "discarded: already known" in _run(tmp_path).stdout


def test_unknown_note_number_is_refused(tmp_path: Path) -> None:
    _session(tmp_path, notes=1)
    result = _run(tmp_path, "--decide", "9", "seeded", "--task", "t-abc")
    assert result.returncode == 2
    assert "no note 9" in result.stderr


def test_decision_needs_its_task_or_reason(tmp_path: Path) -> None:
    _session(tmp_path, notes=1)
    assert _run(tmp_path, "--decide", "1", "seeded").returncode == 2
    assert _run(tmp_path, "--decide", "1", "discarded").returncode == 2


def test_lost_marker_does_not_block_a_fully_decided_session(tmp_path: Path) -> None:
    _session(tmp_path, notes=1)
    NoteLedger(ledger_path(tmp_path, "s1")).append_tally(TallyRow(unparsed_markers=1, at="t"))
    assert _run(tmp_path, "--check").returncode == 1
    # --decide prints the review, which still exits 1 for the lost marker; only --check ends.
    _run(tmp_path, "--decide", "1", "discarded", "--reason", "already known")
    assert _run(tmp_path, "--check").returncode == 0


def test_malformed_decision_row_exits_2(tmp_path: Path) -> None:
    _session(tmp_path, notes=1)
    with ledger_path(tmp_path, "s1").open("a", encoding="utf-8") as stream:
        stream.write('{"kind": "decision", "n": 1, "decision": "discarded"}\n')
    assert _run(tmp_path, "--check").returncode == 2


def test_blank_task_id_is_refused(tmp_path: Path) -> None:
    _session(tmp_path, notes=1)
    assert _run(tmp_path, "--decide", "1", "seeded", "--task", "  ").returncode != 0
    assert _run(tmp_path, "--check").returncode == 1


def _seed(root: Path, *notes: str) -> str:
    ledger = NoteLedger(ledger_path(root, "s1"))
    ledger.open_session(SessionRow(session_id="s1", simulated=False, at="t"))
    for n, text in enumerate(notes, start=1):
        ledger.append(NoteRow(n=n, text=text, step="step-02-constraints", at="t"))
    result = _run(root, "--seed", ",".join(str(n) for n in range(1, len(notes) + 1)))
    assert result.returncode == 0, result.stderr
    return result.stdout.split("Seed these")[1].split("\n", 1)[1]


def test_printed_seed_command_reads_back_as_the_exact_note(tmp_path: Path) -> None:
    note = "shouldn't ask here; see $(printf x) and `id`"
    argv = shlex.split(_seed(tmp_path, note))
    assert argv[:2] == ["python3", ".claude/skills/queue-add/scripts/create_task.py"]
    assert argv[argv.index("--title") + 1] == f"Test-mode note 1: {note}"
    assert f"\n> {note}\n" in argv[argv.index("--body") + 1]


def test_a_note_with_a_candidates_name_or_words_is_held_back(tmp_path: Path) -> None:
    create_profile(tmp_path, "Nuria Puig", handle="nuria")
    EvidenceLog(ProfileStore(tmp_path, "nuria")).append(
        recorded_at="2026-10-06T09:00:00+00:00",
        step="constraints",
        kind="statement",
        text="me despidieron de Zorglub y the pay floor question came",
        source="conversation",
    )
    out = _seed(
        tmp_path,
        "Nuria was asked twice",
        "should not ask about Zorglub",
        "the pay floor question came too early",
        "the step repeats a question",
    )
    lines = out.splitlines()
    assert lines[0].startswith("  note 1: held back") and "name or handle" in lines[0]
    assert lines[1].startswith("  note 2: held back") and "candidate's" in lines[1]
    assert lines[2].startswith("  note 3: held back") and "run of 4 words" in lines[2]
    command = shlex.split("\n".join(lines[3:]))
    assert command[0] == "python3" and "the step repeats a question" in command[-1]
    assert "Zorglub" not in out


def test_a_note_is_held_back_when_a_profile_cannot_be_read(tmp_path: Path) -> None:
    create_profile(tmp_path, "Nuria Puig", handle="nuria")
    log = tmp_path / "nuria" / "profile" / "evidence.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("not a row\n", encoding="utf-8")
    line = _seed(tmp_path, "the step repeats a question")
    assert "held back" in line and "not checked" in line
    (tmp_path / "nuria" / "identity.json").write_text("{", encoding="utf-8")
    result = _run(tmp_path, "--seed", "1")
    assert "note 1: held back" in result.stdout


@pytest.mark.parametrize("identity", [None, "{"])
def test_a_profile_directory_that_cannot_be_read_holds_notes_back(
    tmp_path: Path, identity: str | None
) -> None:
    create_profile(tmp_path, "Nuria Puig", handle="nuria")
    (tmp_path / "ada").mkdir()
    if identity is not None:
        (tmp_path / "ada" / "identity.json").write_text(identity, encoding="utf-8")
    line = _seed(tmp_path, "the step repeats a question")
    assert "held back" in line and "not checked" in line
