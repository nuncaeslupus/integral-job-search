#!/usr/bin/env python3
"""query_notes.py — what test mode has captured, without leaving the session (S11).

Silent capture is the design: a note changes nothing in the conversation,
because a tool that acknowledged one would stop being the thing under test. The
cost is that a note mis-parsed, or eaten by the paste guard, is **invisible by
construction** — and the payload is explicit that a note which vanished quietly
is worse than one that interrupted.

So this is the window into the second channel. It reads the session's note
ledger and prints every note with the step it was made at and the skill it is
addressed in, plus the counts that separate "nothing was noted" from "something
was noted and lost": markers a paste guard declined, and markers that never
closed.

Everything it prints comes out of the ledger file, counters included. That
matters more than it looks: this runs in a different process from the session
that captured the notes, so anything the live channel kept in memory is gone by
the time the owner asks for the list. A count that does not survive the session
cannot audit it.

It is also the end-of-session pass. `--seed` takes the numbers the owner
confirmed and prints the `new_task.py` invocation for each — printed, never
run, because "seed only what was confirmed" has to be a decision a person makes
with the list in front of them.

Run via (from the repo root, with the project's dev environment):
    uv run python3 .claude/skills/test-mode/scripts/query_notes.py \
        --id <session-id> [--input-dir <profiles-root>] [--seed 1,3]

The profiles root defaults to the candidate store resolved from `$INTEGRAL_HOME`
(`integral.state_home`), which refuses any path inside a git work tree —
candidate state never lives in the clone (T51, `docs/distribution.md` §2).

`--decide N seeded --task <t-id>` / `--decide N discarded --reason "<why>"` records
each note's decision in the ledger; `--check` exits 1 while any note has none.

Exit codes: 0 the ledger was read; 1 notes were captured but something was also
lost to a guard or a typo (worth looking at before triage); 2 the ledger could
not be read at all.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(_REPO_ROOT / "src"))

from integral.state_home import (  # noqa: E402
    StateHomeRefused,
    ensure_outside_a_work_tree,
    profiles_root,
)
from integral.test_mode import (  # noqa: E402
    DecisionRow,
    MetaNoteError,
    NoteLedger,
    build_review,
    held_back,
    ledger_path,
    render_review,
    seed_specs,
)


def _confirmed(raw: str | None) -> list[int]:
    if not raw:
        return []
    numbers = []
    for part in raw.replace(",", " ").split():
        try:
            numbers.append(int(part))
        except ValueError:
            print(f"query_notes: {part!r} is not a note number — ignored", file=sys.stderr)
    return numbers


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", required=True, help="the test session's id")
    parser.add_argument(
        "--input-dir",
        default=None,
        help="profiles root (default: the candidate store from $INTEGRAL_HOME)",
    )
    # `--seed` is outside skill-creator's argument canon, deliberately: seeding
    # is this repository's own word for turning a finding into a queue task, and
    # the canon has no verb for it. `--apply` would be the nearest canonical
    # name and would be a lie — nothing is run here, the invocations are
    # printed for a person to read first (decision 4 of the S11 payload).
    parser.add_argument(
        "--seed",
        default=None,
        metavar="N[,N…]",
        help="print the queue-add invocation for these note numbers; nothing is run",
    )
    parser.add_argument(
        "--decide",
        nargs=2,
        metavar=("N", "seeded|discarded"),
        help="record the decision for note N (with --task or --reason); appended to the ledger",
    )
    parser.add_argument("--task", default=None, help="the task id a seeded note became")
    parser.add_argument("--reason", default=None, help="why a note was discarded")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 and list the notes while any has no decision (the session may not end)",
    )
    parser.add_argument("--json", action="store_true", help="print the review as JSON")
    args = parser.parse_args(argv[1:])

    try:
        root = (
            ensure_outside_a_work_tree(args.input_dir, source="--input-dir")
            if args.input_dir
            else profiles_root()
        )
    except StateHomeRefused as exc:
        print(f"query_notes: {exc}", file=sys.stderr)
        return 2

    path = ledger_path(root, args.id)
    if not path.is_file():
        print(f"query_notes: no note ledger at {path}", file=sys.stderr)
        print("test mode — 0 note(s) captured\n  (none)")
        return 2

    ledger = NoteLedger(path)
    if args.decide:
        try:
            ledger.decide(
                DecisionRow(
                    n=int(args.decide[0]),
                    decision=args.decide[1],
                    task=args.task,
                    reason=args.reason,
                    at=datetime.now(UTC).isoformat(timespec="seconds"),
                )
            )
        except (ValueError, MetaNoteError) as exc:
            print(f"query_notes: {exc}", file=sys.stderr)
            return 2

    try:
        review = build_review(ledger)
    except (ValueError, MetaNoteError) as exc:  # pydantic's ValidationError is a ValueError
        print(f"query_notes: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(review.model_dump(mode="json"), ensure_ascii=False, indent=2))
    else:
        print(render_review(review))

    if args.check and review.undecided:
        print("\nUndecided — the session may not end:", file=sys.stderr)
        for row in review.undecided:
            print(f"  {row.n}. {row.text}", file=sys.stderr)
        return 1
    if args.check:
        # Lost markers are printed above, but no decision can clear them, so they
        # must not stop the session from ending once every note is decided.
        return 0

    confirmed = _confirmed(args.seed)
    if confirmed:
        print("\nSeed these — run each yourself, after reading it:")
        texts = {row.n: row.text for row in review.rows}
        for spec in seed_specs(review, confirmed):
            reason = held_back(texts[spec.note_n], root)
            if reason:
                print(f"  note {spec.note_n}: held back, {reason}")
            else:
                print("  " + spec.shell_line())

    # A guard that ate a marker is not an error, but it is the one thing worth
    # noticing before triage: the note the owner thinks they made may not be in
    # the list they are about to confirm from.
    return 1 if (review.unparsed_markers or review.unclosed_markers) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
