---
name: step-04-traits
description: Step 4 (`traits`) of the candidate process — scores traits from accumulated evidence — never a personality quiz. Do NOT use for deriving weights or presenting a ranked list — those read `traits.json`, they do not produce it.
---

# step-04-traits

The candidate sees how they work — described from what they have said rather than from a personality quiz — with the episodes behind each line.

CANARY: step-04-traits-loaded-2026-08-18-f42ed484-730ac2a6d1508a06

**Offered.** May be declined at any time; declining never blocks a required step downstream (§2.5).

## When to load

Load when the candidate's session is at step 4 (`traits`) of the thirteen-step
process (`status/spec-v2-steps.md`) — the previous step finished, or the step runtime's
`offered()`/`decide_resumption()` (T34/T35) names `traits` as where this candidate should
be. Phase: **first_run**.

If the runtime (`integral.step_runtime.offered`) is not offering `traits` for this candidate, defer to whichever step it does offer instead of running this one out of turn.

## Preconditions and inputs

Trait evidence exists, which History normally supplies. With no evidence at all, say so and recommend History first — it is where the evidence comes from — instead of asking a person to rate themselves out of ten.

**Reads:** `profile/evidence.jsonl` rows bearing on trait dimensions; `profile/stories.jsonl`; `traits.json` from a previous scoring run.

## Lead with the recommendation

The tool knows which evidence is missing; the candidate does not. When a trait is short of
evidence, recommend the one next move — another story from a past role, or the History step —
with the reason in a clause, and name the alternative second. Never a neutral menu.

```text
"I'd recommend one more story from your last role before I score this — nothing so far shows how you handle disagreement, and that's the trait the adverts lean on most. Or we can stop here and look at real jobs with what I have."
```

## Protocol — the manner, not the mechanism

- Score first, ask second — most of the work is already done, and the candidate should see that before being asked anything.
- Present the scored traits with their evidence, invite disagreement, then ask about the traits still below the floor: **two independent episodes recorded on two separate occasions.** Ask for those by asking for another situation, never by announcing a quota.
- **Weight recent and relevant experience above the rest** — episodes carry `occurred_at`, so age is computable; evidence from long ago or a field the candidate has left counts for less and is never the sole support for a score.
- A candidate who disagrees with a score is right by default — record the disagreement as evidence and rescore.

**Say what is happening before a silence.** Work the candidate waits through — creating their profile, running a check, saving what they have just said — is named **before** it starts, in one short line, and closed when it finishes. Acknowledge the person first, then do the work, then come back to them; never open a run of tool calls on someone who has just answered. An unexplained pause is indistinguishable from a tool that has hung, and the candidate has no way to ask.

In this step that sounds like:

```text
"Scoring what you've told me against the traits — bear with me a moment."
…then, once the work is finished…
"Thanks for waiting. Here's what came out of that: …"
```

**Never:**

- Never voice a judgement about whether an inference sounds like a stereotype — make it silently and act on it by asking a better question.
- Never assume an average score for a declined or unscored trait — that is an invented person.

## Storing what they say

`profile/traits.json` is rebuilt from the evidence log by `score_if_due`: never write it, or a
score, by hand. The verdict to present per trait is `trait_sufficiency_readings`: `sufficient` with
the episodes behind it, or `insufficient` with the count.

```python
from datetime import UTC, datetime

from integral.decline import DeclineLedger
from integral.dimensions import load_dimensions
from integral.identity import ProfileStore
from integral.profile import EvidenceLog
from integral.profile_capture import capture
from integral.scoring import score_if_due
from integral.state_home import profiles_root
from integral.trait_sufficiency import trait_sufficiency_readings

store = ProfileStore(profiles_root(), "<handle>")
log, ledger = EvidenceLog(store), DeclineLedger(store)
now = datetime.now(UTC).isoformat(timespec="seconds")

# A further situation is an `episode`; a disagreement with a score is a `statement`.
capture(
    log, ledger, step="traits", kind="statement", source="conversation", recorded_at=now,
    text="That job had no room for new ideas; at home I build my own tools.", dimensions=["creativity"],
)
score_if_due(store, "step_boundary", at=now)   # rescore after what they said
for reading in trait_sufficiency_readings(log, ledger, load_dimensions()):
    print(reading.dimension_id, reading.status, reading.episodes, reading.evidence)
```

A trait they do not want assessed is `ledger.decline("<dimension>", step="traits", at=now)`.

## Stop rule

Every trait is either scored or explicitly `insufficient` with its count, and the candidate has seen the profile. **Hard cap: 10 questions.**

## When declined

Traits is offered, and the step people are most likely to find odd. Declining leaves every trait `insufficient`, which the ranking handles by not weighting them.

## Outputs

`profile/traits.json` (derived) — per trait a score with evidence row ids, or `insufficient` with a count. Phrased so it could survive into a letter: "works well under pressure", never `stress_tolerance: 0.72`.

## Boundary

**Invite forward; never close by offering to end the session.** Leaving is always allowed and
never the suggestion — the exit is offered only when the session has actually run long, or the
candidate sounds tired, and never as the standard close of this step. Naming it every time asks
someone who has answered four steps four separate times whether they would rather leave.
This governs the **exit** alone. §3.3's *offered skip* — "we can stop here and go look at real
jobs with what I have" — is a move **forward** to a provisional ranking, not a way out, and is
offered at the end of every first-run step exactly as that section requires.

What the tool says out loud when the step ends, verbatim — the settled example from the spec:

```text
"That's what I've got: you like a lot of autonomy, you're happier fixing than launching, and I don't have enough yet on how you take pressure. I'd put some real adverts in front of you next, because that's where this starts paying off — what you say about a concrete job tells me more than any of these scores. Shall I?"
```

Writes `last_activity`.

If the conversation is already long, `CLAUDE.md`, section "Suggest compacting once, at a step boundary", says whether and how to suggest compacting here.

## Checkpoint — the number, not the prose

The step's acceptance gate is **`trait_evidence_sufficiency == 1.0`**,
owned by **T28**. That gate is a build-time measurement over evidence this step's
conversation produces; it is not computed here, and this skill's prose never asserts it passed.

What this skill checks, mechanically, before ending the step: run
`${CLAUDE_SKILL_DIR}/scripts/run_checkpoint.py --id <handle> [--input-dir <profiles-root>]`,
this skill's own checkpoint script. It reads the candidate's
`session/state.json` (T35) and profile tree (T34) and reports whether this step's *machine-visible*
half of the stop rule is met — every artefact `traits` produces is present, and nothing is
left outstanding in the recorded position — never by asking the model to eyeball the transcript
and decide.

Exit 0 means that half is satisfied *and* this step's acceptance gate is built, so the run
may be read as the step having passed. Exit 1 means coverage is not met (still open, or
blocked on a missing input). Exit 2 means the candidate or step could not be read. Exit 3
means coverage is met but the gate is not built, so the step cannot be certified — a
covered step is not a passed one (D-21).

The script writes its result to the candidate's own tree at `session/checkpoint-traits.json`, never to a shared or
global path.

## Gotchas

- Scoring also triggers outside this step: at any step boundary, on request, or when the batch threshold of **20** new trait-bearing evidence rows is reached — this step's checkpoint may find scoring already current on entry.
- Trait scores never appear in a generated CV or letter, and never leave the machine.
