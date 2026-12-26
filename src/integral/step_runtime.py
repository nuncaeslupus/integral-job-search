"""The step graph at runtime: what may run, what is owed, how good it is (T34).

T30 made §3.1's declarations machine-checkable. This reads them against a live
profile and answers the three questions §3.1 says the graph exists to answer:

* **which steps may run now?** — `runnable`, over steps whose every
  non-optional input is present;
* **what is still owed?** — `owed`, the missing outputs and the step that
  produces each;
* **how good is what we have?** — `sufficiency`: L0 a handle, L1 constraints
  resolved, L2 traits scored *and* weights fitted.

**The rule that matters is that a required step is never blocked by an offered
one.** §2.5 promises any offered step may be declined; if the runtime refuses to
run Constraints because Intake never produced `claimed_facts`, that promise is
false in code however true it is in prose. T30 proves the property over the
declarations; this proves it over a real tree, by declining everything optional
and walking 0 → 2 → 7 → 8 → 9 to a ranking.

**Presence is detected, never asserted.** Each artefact has a detector that
looks at the candidate's tree, so `unrunnable_step_dispatches` measures what is
actually there. Two detectors do more than check a file exists, and both times
for the same reason — an empty file of the right name is not the artefact:

* `weights` needs fitted part-worths. T6 writes the file shaped-but-empty at
  every rebuild so "no weights yet" is a fact at a known revision rather than a
  missing file; treating that as weights would make every ranking read L2.
* `constraints` needs fields, each in one of the three states §3.1 names. T24
  pins the field set and T41 owns the engine that fills it; what is enforced
  here is only that an unresolved file does not count as resolved.

**A loop step is not finished by a file that exists** (#1169, #1170). Steps 7-10
recur, so last cycle's offers, extractions and ranking are still on disk when the
next cycle opens. They stay offered for as long as their inputs exist, and whether
one is *done* is asked of what it wrote in this cycle: see `cycle_gaps`.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from integral.connectors import SEARCH_SOURCE
from integral.identity import IdentityError, ProfileStore
from integral.lifecycle import LifecycleRecord
from integral.offers import Offer, is_advert, load_offers
from integral.process_spec import Step, StepList, load_steps
from integral.profile import EvidenceLog, EvidenceRow

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T34.json"

Sufficiency = Literal["L0", "L1", "L2"]

# The three states §3.1 says every constraint field must be in for constraints
# to count as resolved. T24 pins the field set; these are the states.
RESOLVED_STATES = frozenset({"stated", "declined", "unknown"})


class RuntimeError_(Exception):
    """The runtime cannot read the graph or the profile."""


Detector = Callable[["ProfileView"], bool]


class ProfileView:
    """One candidate's tree, read once, so a decision is made over one snapshot.

    Every question below is asked several times per turn; asking the filesystem
    each time would let a step be offered against a tree that had changed since
    the check that offered it.
    """

    def __init__(self, store: ProfileStore) -> None:
        self.store = store
        self._rows: list[EvidenceRow] | None = None

    @property
    def rows(self) -> list[EvidenceRow]:
        if self._rows is None:
            log = EvidenceLog(self.store)
            self._rows = log.effective_rows() if log.exists() else []
        return self._rows

    def has_file(self, *parts: str) -> bool:
        path = self.store.path(*parts)
        return path.is_file() and path.stat().st_size > 0

    def has_any_under(self, *parts: str) -> bool:
        directory = self.store.path(*parts)
        return directory.is_dir() and any(path.is_file() for path in directory.rglob("*"))

    def json_at(self, *parts: str) -> Any:
        if not self.has_file(*parts):
            return None
        try:
            return json.loads(self.store.path(*parts).read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            # A malformed derived file is an absent artefact, not a present one.
            # Reading it as present would offer a step that then cannot run.
            return None

    def rows_of_kind(self, kind: str) -> list[EvidenceRow]:
        return [row for row in self.rows if row.kind == kind]


def _constraints_resolved(view: ProfileView) -> bool:
    payload = view.json_at("profile", "constraints.json")
    if not isinstance(payload, dict):
        return False
    fields = payload.get("fields")
    if not isinstance(fields, dict) or not fields:
        return False
    return all(
        isinstance(value, dict) and value.get("state") in RESOLVED_STATES
        for value in fields.values()
    )


def _weights_fitted(view: ProfileView) -> bool:
    payload = view.json_at("profile", "weights.json")
    return isinstance(payload, dict) and bool(payload.get("part_worths"))


def _trait_evidence(view: ProfileView) -> bool:
    """Anything the candidate said that bears on a dimension.

    Not "the traits step ran": History produces trait evidence too, and so does
    continuous capture (T28). The artefact is the evidence, not its source.
    """
    return any(row.dimensions for row in view.rows if row.kind in {"episode", "statement"})


# Artefact id → how to tell whether this candidate has it. The ids are the ones
# T30 encoded from §3.1, so a step's declarations and this table cannot drift
# apart silently — `unknown_artefacts` fails the gate when they do.
DETECTORS: dict[str, Detector] = {
    "handle": lambda view: view.has_file("identity.json"),
    "session_state": lambda view: view.has_file("session", "state.json"),
    "cv_master": lambda view: view.has_file("cv", "master.json"),
    "claimed_facts": lambda view: (
        view.has_file("cv", "master.json") or any(row.step == "intake" for row in view.rows)
    ),
    "constraints": _constraints_resolved,
    "currency": _constraints_resolved,
    "locale": lambda view: view.has_file("identity.json"),
    "stories": lambda view: view.has_file("profile", "stories.jsonl"),
    "trait_evidence": _trait_evidence,
    "traits": lambda view: bool((view.json_at("profile", "traits.json") or {}).get("dimensions")),
    "reaction_evidence": lambda view: bool(view.rows_of_kind("reaction")),
    "outcome_evidence": lambda view: bool(view.rows_of_kind("outcome")),
    "weights": _weights_fitted,
    "offers": lambda view: view.has_any_under("offers"),
    "extractions": lambda view: view.has_any_under("extractions"),
    "rankings": lambda view: view.has_any_under("rankings"),
    "generated_documents": lambda view: view.has_any_under("cv", "generated"),
    "interview_preparation": lambda view: view.has_any_under("interviews"),
    "interview_lessons": lambda view: any(row.step == "interview_log" for row in view.rows),
}


def settled_extractions(view: ProfileView) -> tuple[int, int]:
    """`(extractions that settled a dimension, extractions read)` for this candidate — D-19.

    The `extractions` detector answers "is the artefact present", and a file
    whose `scores` are empty is present. That is the seam D-19 found: for a
    Barcelona construction worker the extractor settled **0 of 25** dimensions
    on all seven adverts, wrote a file per offer, and step 8 reported coverage
    met over a vocabulary that had matched nothing.

    Presence and reach are kept apart rather than folded together, for D-21's
    reason: an extraction that settled nothing is not a missing artefact — the
    step ran and produced exactly what it had to say — so reporting it as absent
    would read as "still working" instead of "this vocabulary does not cover
    this market".

    A payload that is not an object, or carries no `scores` key, is read but not
    counted as settled. That is the honest reading of a file this step did not
    write in its own shape.
    """
    directory = view.store.path("extractions")
    if not directory.is_dir():
        return (0, 0)
    read = 0
    settled = 0
    for path in sorted(directory.glob("*.json")):
        payload = view.json_at("extractions", path.name)
        if not isinstance(payload, dict):
            continue
        read += 1
        if payload.get("scores"):
            settled += 1
    return (settled, read)


def present_artefacts(view: ProfileView, steps: StepList) -> set[str]:
    """Which artefacts this candidate has, external ones included.

    External artefacts are always present by definition — they exist before the
    process starts — so they are added rather than detected.
    """
    present = {artefact for artefact, detector in DETECTORS.items() if detector(view)}
    return present | set(steps.external_artefacts)


def unknown_artefacts(steps: StepList) -> list[str]:
    """Artefacts the graph names that no detector can see.

    Without this the runtime silently treats a newly declared input as absent
    forever, and the step that reads it is never offered — a step disappearing
    from the process because somebody added a line to the JSON.
    """
    named = {read.artefact for step in steps.steps for read in step.reads}
    named |= {artefact for step in steps.steps for artefact in step.produces}
    return sorted(named - set(DETECTORS) - set(steps.external_artefacts))


# ---------------------------------------------------------------------------
# the three questions


@dataclass(frozen=True)
class Blocked:
    """A step that cannot run, and the inputs that are why."""

    step: str
    missing: tuple[str, ...]

    def reason(self) -> str:
        return f"{self.step} needs {', '.join(self.missing)}"


@dataclass(frozen=True)
class Owed:
    """An output nothing has produced yet, and the step that would."""

    artefact: str
    step: str


def missing_inputs(step: Step, present: Iterable[str]) -> tuple[str, ...]:
    """The non-optional inputs this step does not have. Optional is optional."""
    have = set(present)
    return tuple(
        read.artefact for read in step.reads if not read.optional and read.artefact not in have
    )


def is_runnable(step: Step, present: Iterable[str]) -> bool:
    return not missing_inputs(step, present)


# ---------------------------------------------------------------------------
# the loop: what a recurring step did in this cycle


#: The sources of an advert that reached the store without a request of ours (a
#: paste, a page read in the candidate's browser, a web search), so with no fetch row.
_UNFETCHED_SOURCES = frozenset({"manual", SEARCH_SOURCE})

#: Statuses step 8 still owes a reading: collected, or picked and not yet sent.
_TO_READ = frozenset({"new", "shortlisted"})


def _instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _json_object(view: ProfileView, *parts: str) -> dict[str, Any] | None:
    try:
        payload = view.json_at(*parts)
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _log_rows(view: ProfileView, *parts: str) -> list[dict[str, Any]]:
    if not view.store.exists(*parts):
        return []
    return [row for row in view.store.read_jsonl(*parts) if isinstance(row, dict)]


def _lifecycle(view: ProfileView, offer_id: str) -> LifecycleRecord | None:
    try:
        raw = view.store.read_json("offers", "lifecycle", f"{offer_id}.json")
        return LifecycleRecord.model_validate(raw)
    except (IdentityError, OSError, ValueError):
        return None


def _adverts(view: ProfileView) -> list[Offer]:
    return [offer for offer in load_offers(view.store).offers if is_advert(offer)]


def _sourced_at(view: ProfileView) -> datetime | None:
    """When sourcing last brought adverts in: a fetch that listed some, or one stored by hand.

    A refused or empty fetch brought nothing. The employer's own copy of an advert
    (`canonical_ad`) is stored while a ranking is being presented, so it is not a
    new search and does not start a cycle.
    """
    stamps = [
        _instant(row.get("at"))
        for row in _log_rows(view, "offers", "_fetches.jsonl")
        if row.get("status") == 200 and isinstance(row.get("items"), int) and row["items"] > 0
    ]
    for offer in _adverts(view):
        if offer.source in _UNFETCHED_SOURCES:
            record = _lifecycle(view, offer.id)
            stamps.append(_instant(record.collected_at if record else offer.fetched_at))
    return max((stamp for stamp in stamps if stamp), default=None)


def _rankings(view: ProfileView) -> tuple[list[tuple[datetime, dict[str, Any] | None]], list[str]]:
    """Every ranking oldest first, and the files whose moment cannot be read."""
    directory = view.store.path("rankings")
    dated: list[tuple[datetime, dict[str, Any] | None]] = []
    undated: list[str] = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        payload = _json_object(view, "rankings", path.name)
        when = _instant((payload or {}).get("run_id")) or _instant(path.stem)
        if when is None:
            undated.append(path.name)
        else:
            dated.append((when, payload))
    return sorted(dated, key=lambda entry: entry[0]), undated


def _undated_gaps(undated: Iterable[str]) -> list[str]:
    return [f"rankings/{name} has no readable date, so it may be the newest" for name in undated]


def _sourcing_gaps(view: ProfileView) -> list[str]:
    """This cycle's search ran: after the last ranking, and under today's constraints."""
    if not _adverts(view):
        return ["no readable advert is stored"]
    sourced = _sourced_at(view)
    if sourced is None:
        return ["no search is on record as having returned adverts"]
    rankings, undated = _rankings(view)
    gaps = _undated_gaps(undated)
    if rankings and sourced <= rankings[-1][0]:
        gaps.append("no search has returned adverts since the last ranking")
    stated = [_instant(row.recorded_at) for row in view.rows_of_kind("constraint")]
    if any(stamp > sourced for stamp in stated if stamp):
        gaps.append("a constraint was stated after the last search")
    return gaps


def undecided_adverts(view: ProfileView) -> list[Offer]:
    """The live adverts: stored, collected or picked, and not a copy of another one."""
    return [
        offer for offer in _adverts(view) if offer.status in _TO_READ and offer.duplicate_of is None
    ]


def dimension_reading(view: ProfileView, offer_id: str) -> dict[str, Any] | None:
    """The advert's stored extraction, or `None` when step 8 has not read its dimensions."""
    read = _json_object(view, "extractions", f"{offer_id}.json") or {}
    # `scores` and `unsettled` together name every dimension the pass looked at. Both
    # empty is a file made by something else (`skill_requirement store` starts one).
    if read.get("offer_id") != offer_id or not (read.get("scores") or read.get("unsettled")):
        return None
    return read


def _understanding_gaps(view: ProfileView) -> list[str]:
    """Every advert still to be decided on has been read against the dimension model."""
    waiting = [offer.id for offer in undecided_adverts(view)]
    if not waiting:
        return ["no new or shortlisted advert is stored to read"]
    return [
        f"{offer_id} has no extraction"
        for offer_id in waiting
        if dimension_reading(view, offer_id) is None
    ]


def _ranking_gaps(view: ProfileView) -> list[str]:
    """The newest ranking orders something, and is no older than what it should order."""
    rankings, undated = _rankings(view)
    gaps = _undated_gaps(undated)
    if not rankings:
        return gaps or ["no ranking is stored"]
    ran, payload = rankings[-1]
    if payload is None or not isinstance(payload.get("pareto"), list) or not payload["pareto"]:
        return [*gaps, "the newest ranking orders no offer"]
    sourced = _sourced_at(view)
    if sourced is not None and sourced > ran:
        gaps.append("adverts arrived after the newest ranking")
    if payload.get("profile_revision") != EvidenceLog(view.store).revision().as_json():
        gaps.append("the profile has changed since the newest ranking")
    return gaps


def _feedback_gaps(view: ProfileView) -> list[str]:
    """The candidate said something about the list now in front of them.

    Feedback re-ranks, so the newest ranking is normally *later* than the words that
    caused it. The words belong to this cycle when they came after the last search and
    after the ranking before the newest one, and after a list was shown. A choice made
    without a reason writes no evidence row; the offer's own history holds it.
    """
    rankings, undated = _rankings(view)
    if undated:
        return _undated_gaps(undated)
    opened = [stamp for stamp in (_sourced_at(view), *(at for at, _ in rankings[-2:-1])) if stamp]
    start = max(opened, default=datetime.min.replace(tzinfo=UTC))
    shown = [
        (at, {str(offer_id) for offer_id in row.get("offer_ids", ())})
        for row in _log_rows(view, "search", "presentations.jsonl")
        if (at := _instant(row.get("at"))) is not None and at >= start
    ]
    said: list[tuple[datetime | None, str | None]] = [
        (_instant(row.recorded_at), row.about.id if row.about else None)
        for row in view.rows
        if row.step == "feedback" and row.text.strip()
    ]
    for offer_id in {offer_id for _, ids in shown for offer_id in ids}:
        record = _lifecycle(view, offer_id)
        said += [
            (_instant(event.at), offer_id)
            for event in (record.history if record else ())
            if event.to_status == "shortlisted"
        ]
    for at, about in said:
        if at is None or at <= start:
            continue
        if any(seen <= at and (about is None or about in ids) for seen, ids in shown):
            return []
    return ["nothing the candidate said about the list now shown is recorded"]


_CYCLE_CHECKS: dict[str, Callable[[ProfileView], list[str]]] = {
    "sourcing": _sourcing_gaps,
    "understanding": _understanding_gaps,
    "ranking": _ranking_gaps,
    "feedback": _feedback_gaps,
}


def cycle_gaps(step: Step, view: ProfileView) -> list[str]:
    """What a loop step has still to do in this cycle; empty when it is done.

    A step outside the loop has no cycle and no gaps here. A loop step with no check
    is reported as a gap, so a step added to the loop is never done by default.
    """
    if step.phase != "loop":
        return []
    check = _CYCLE_CHECKS.get(step.id)
    return check(view) if check else [f"{step.id} is a loop step with no completion check"]


def is_finished(step: Step, present: Iterable[str], view: ProfileView | None = None) -> bool:
    """A step is done when everything it produces exists; a loop step, when this cycle's work does.

    `present` cannot answer for a loop step: its artefacts outlive the cycle that wrote
    them, and step 10 shares its two with steps 5 and 12. So that question needs `view`.
    """
    if step.phase == "loop":
        if view is None:
            raise RuntimeError_(f"{step.id} is a loop step: whether it is done needs the profile")
        return not cycle_gaps(step, view)
    have = set(present)
    return all(artefact in have for artefact in step.produces)


def runnable(view: ProfileView, steps: StepList | None = None) -> list[Step]:
    """Every step whose declared inputs are satisfied, in journey order."""
    steps = steps or load_steps()
    present = present_artefacts(view, steps)
    return [step for step in sorted(steps.steps, key=lambda s: s.n) if is_runnable(step, present)]


def offered(view: ProfileView, steps: StepList | None = None) -> list[Step]:
    """The steps worth offering: runnable, and not a first-run step already finished.

    A finished first-run step is not offered again here. Re-entering one is what
    the freshness triggers of §5.2 are for (T36), and they say why — which is a
    different thing from a step still being outstanding.

    The other two phases are never used up (`phases` in `spec-v2-steps.json`): the
    loop is "the recurring cycle the candidate lives in", and steps 11-12 run "any
    number of times". They are offered whenever their inputs are there.
    """
    steps = steps or load_steps()
    present = present_artefacts(view, steps)
    return [
        step
        for step in sorted(steps.steps, key=lambda s: s.n)
        if is_runnable(step, present)
        and (step.phase != "first_run" or not is_finished(step, present))
    ]


def blocked(view: ProfileView, steps: StepList | None = None) -> list[Blocked]:
    """Steps that cannot run yet, each with the inputs it is waiting on."""
    steps = steps or load_steps()
    present = present_artefacts(view, steps)
    return [
        Blocked(step=step.id, missing=missing)
        for step in sorted(steps.steps, key=lambda s: s.n)
        if (missing := missing_inputs(step, present))
    ]


def owed(view: ProfileView, steps: StepList | None = None) -> list[Owed]:
    """What is still missing, and which step would produce it.

    This is what makes "where were we?" answerable, and it is why the answer
    can name a step rather than a feeling.
    """
    steps = steps or load_steps()
    present = present_artefacts(view, steps)
    return [
        Owed(artefact=artefact, step=step.id)
        for step in sorted(steps.steps, key=lambda s: s.n)
        for artefact in step.produces
        if artefact not in present
    ]


def sufficiency(view: ProfileView, steps: StepList | None = None) -> Sufficiency:
    """§3.1's three levels, computed from what exists — never asserted.

    L2 needs both traits scored *and* weights fitted. A ranking that recorded
    L2 on the strength of one of them would be labelled as explaining itself in
    salary-equivalent terms while having no salary equivalence to explain with.
    """
    present = present_artefacts(view, steps or load_steps())
    if "handle" not in present:
        return "L0"
    if "constraints" not in present:
        return "L0"
    if "traits" in present and "weights" in present:
        return "L2"
    return "L1"


@dataclass(frozen=True)
class Situation:
    """Everything the runtime can say about where a candidate is, in one answer."""

    sufficiency: Sufficiency
    offered: tuple[str, ...]
    runnable: tuple[str, ...]
    blocked: tuple[Blocked, ...]
    owed: tuple[Owed, ...]


def look(view: ProfileView, steps: StepList | None = None) -> Situation:
    steps = steps or load_steps()
    return Situation(
        sufficiency=sufficiency(view, steps),
        offered=tuple(step.id for step in offered(view, steps)),
        runnable=tuple(step.id for step in runnable(view, steps)),
        blocked=tuple(blocked(view, steps)),
        owed=tuple(owed(view, steps)),
    )


# ---------------------------------------------------------------------------
# the gate


def _produce(store: ProfileStore, artefact: str) -> None:
    """Write whatever makes `artefact` present, as the owning step would.

    Only what the probe needs. Each writer is the *minimum* that the detector
    accepts, which is deliberate: a probe that wrote generous fixtures would
    pass detectors that a real step's output would not.
    """
    if artefact in {"handle", "locale"}:
        # Both come from `identity.json`, which creating the profile wrote —
        # identification is the one step whose output exists before it runs.
        return
    if artefact == "session_state":
        store.write_json({"handle": store.handle, "sufficiency": "L0"}, "session", "state.json")
    elif artefact in {"constraints", "currency"}:
        store.write_json(
            {"fields": {"remote_work": {"state": "stated", "evidence": ["ev-000001"]}}},
            "profile",
            "constraints.json",
        )
    elif artefact == "offers":
        store.write_json({"id": "o1"}, "offers", "o1.json")
    elif artefact == "extractions":
        store.write_json({"offer_id": "o1", "dimensions": {}}, "extractions", "o1.json")
    elif artefact == "rankings":
        store.write_json({"level": "L1", "offers": ["o1"]}, "rankings", "2026-08-18T00-00-00.json")
    elif artefact == "traits":
        store.write_json(
            {"dimensions": {"team_autonomy": {"evidence_count": 2}}}, "profile", "traits.json"
        )
    elif artefact == "weights":
        store.write_json({"part_worths": {"team_autonomy": 120.0}}, "profile", "weights.json")
    else:  # pragma: no cover - the probe only produces what it names
        raise RuntimeError_(f"the probe does not know how to produce {artefact!r}")


REQUIRED_TRACE = ("identify", "constraints", "sourcing", "understanding", "ranking")


def probe_runtime(root: Path, steps: StepList | None = None) -> tuple[int, list[str]]:
    """Walk the required-only trace, declining everything offered, and watch.

    Two things are checked at every stage, and they are different failures:

    * **nothing unrunnable is ever offered** — the gate's own metric. A step
      whose non-optional input is missing must not appear in the offered set,
      because a dispatcher takes that set at its word.
    * **the required trace keeps moving** — 0 → 2 → 7 → 8 → 9 completes with
      every offered step declined. If it stalls, §2.5's promise is false in
      code, which is exactly the shape of the PR #16 defect one level up.
    """
    from integral.identity import create_profile

    steps = steps or load_steps()
    failures: list[str] = []
    probes = 0

    stray = unknown_artefacts(steps)
    probes += 1
    if stray:
        failures.append(f"the graph names artefacts no detector can see: {', '.join(stray)}")

    identity = create_profile(root, "Probe One", handle="probe-one")
    store = ProfileStore(root, identity.handle)
    by_id = {step.id: step for step in steps.steps}

    for expected in REQUIRED_TRACE:
        view = ProfileView(store)
        present = present_artefacts(view, steps)

        probes += 1
        wrongly_offered = [
            step.id for step in offered(view, steps) if missing_inputs(step, present)
        ]
        if wrongly_offered:
            failures.append(
                f"offered {', '.join(wrongly_offered)} without their inputs, at {expected}"
            )

        probes += 1
        if missing_inputs(by_id[expected], present):
            missing = ", ".join(missing_inputs(by_id[expected], present))
            failures.append(
                f"required step {expected!r} is blocked on {missing} with every offered "
                "step declined — §2.5 promises it is not"
            )
            break

        # Run it, and *decline everything else*: nothing optional is produced.
        for artefact in by_id[expected].produces:
            _produce(store, artefact)

    # The ranking exists, and without weights it is provisional.
    probes += 1
    level = sufficiency(ProfileView(store), steps)
    if level != "L1":
        failures.append(f"a ranking with no weights fitted reads {level}, not L1")

    for artefact in ("traits", "weights"):
        _produce(store, artefact)
    probes += 1
    if sufficiency(ProfileView(store), steps) != "L2":
        failures.append("traits scored and weights fitted did not reach L2")

    return probes, failures


# Raised to what `probe_runtime` carries — 13, zero slack — because 8
# tolerated five deleted probes silently, with no margin argued (T159).
MINIMUM_PROBES = 13


def write_evidence(evidence: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    """Measure `unrunnable_step_dispatches` in a throwaway tree and record it."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="integral-t34-") as tmp:
        probes, failures = probe_runtime(Path(tmp) / "profiles")
    measured: dict[str, Any] = {
        "unrunnable_step_dispatches": len(failures),
        "probes_run": probes,
        "required_trace": list(REQUIRED_TRACE),
        "failures": failures,
    }
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps(measured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return measured


def _main(argv: list[str]) -> int:
    """`python -m integral.step_runtime [path]` → T34's gate evidence."""
    positional = [arg for arg in argv[1:] if not arg.startswith("--")]
    target = Path(positional[0]) if positional else DEFAULT_EVIDENCE_PATH
    measured = write_evidence(target)
    print(json.dumps(measured, ensure_ascii=False))
    if measured["probes_run"] < MINIMUM_PROBES:
        print(
            f"only {measured['probes_run']} probes ran (floor {MINIMUM_PROBES}) — "
            "the trace stopped early, so nothing downstream was measured",
            file=sys.stderr,
        )
        return 3
    for failure in measured["failures"]:
        print(failure, file=sys.stderr)
    return 1 if measured["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
